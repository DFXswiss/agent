"""Signed HTTP client of the runner (03-api.md section 1, 05-runner.md section 2.3).

Every request is signed with `agent-request-v1` (texts of the legacy `agent_cli.keys.request_text`, a read-only
import allowed by 00-overview.md section 5): key ID `device.<32 hex>`, METHOD, the hub's host line, the target as sent
(path and `?query`), the time `YYYY-MM-DDTHH:MM:SSZ`, a fresh 16-byte nonce and `sha256_hex(body)`, in the headers
`Agent-Key`, `Agent-Time`, `Agent-Nonce` and `Agent-Signature`.

Every answer must be signed by the **pinned** hub key with `agent-response-v1` (`agent_cli.keys.response_text`) for
exactly this request (key ID, nonce, time) and be within 120 s of the local clock. An answer that is unsigned,
signed by another key, altered, stale, compressed, larger than the limit or a redirect is a transport error
(`HubTransportError`, retried by the caller) and its body is never used; an unsigned error body yields at most a
`claimed` code for the log line. Redirects are never followed. A verified refusal is a `HubRefusal` with a code of
the closed list `codes.HUB_ERROR_CODES`; a verified refusal with a code outside that list is a transport error too.

Connections (KOR-18): the client keeps an idle connection for at most `KEEPALIVE_EXPIRY_S`, well below the hub's
idle limit (`agent-hub serve`: 120 s; plain servers often close after 5 s), so it does not send on a connection the hub
is closing. When a request still fails on a **reused** connection before any byte of the answer arrived (the hub
closed it while the request was in flight: `RemoteProtocolError`, `ReadError`, `WriteError`), it is sent exactly once
more, signed anew (time, nonce) with the same body; the pool has dropped the broken connection and takes a new one or
another idle one, and a failure of the repeat is final. This is safe because every device endpoint
treats a repeated identical body as a repeat (outbox items by `origin_seq`, responses by `seq`, credential writes by
the stored bytes, operations by their ID; reads have no effect). One exception is accepted: `POST
/v1/device/github-budgets` adds a report's counts, so a repeat after the hub carried out the first attempt counts it
twice; the case means the hub closed a connection the request was already on, and a report covers seconds of counts
(ADR-1051 addendum "limit and remaining of one word, and a report counted once"). A repeat that fails keeps `sent` of
the first attempt, which went out. A failure on a new connection, a timeout, a failure
after the answer began, and every answer that does not verify are not repeated. `HubTransportError` names whether the
connection was reused and the class of the transport error (`describe()`), never secrets.

Lanes, deadline and self-healing (c92f3ca0, 2026-12-08: a runner that had run for 19 h failed every hub request with
`hub_unreachable` and causes `PoolTimeout`, `ConnectError`, `ReadTimeout` for over an hour while the hub answered other
devices and a fresh `curl` of the same host; only a restart of the daemon helped, and five tasks showed no event for
over an hour):

- **Two pools.** httpx's timeouts bound each phase of a request (connect, one write, one read, the wait for a free
  connection), not the request: a body that leaves slowly, or an answer that arrives slowly, keeps its connection as
  long as every single step makes progress within `REQUEST_TIMEOUT_S`. A 4 MiB context chunk on a slow uplink holds a
  connection for minutes, and every request of the daemon - inbox, reconcile, responses to requests, operation
  registration, uploads - shared one pool, so slow uploads and stuck connections starved the requests that steer the
  device, which then failed after the pool's waiting time with `PoolTimeout`. The client keeps one pool per lane:
  `control` for the small requests that steer the device and `bulk` for the large ones (`lane_of`: a body above
  `BULK_BODY_BYTES`, or the chunks of a context in either direction), each with its own connection bound
  (`LANE_CONNECTIONS`). A lane never waits for a connection of the other.
- **A deadline per attempt.** Every attempt - from the wait for a connection to the last byte of the answer - ends after
  `CONTROL_DEADLINE_S` (`control`) or `BULK_DEADLINE_S` (`bulk`) as `hub_unreachable` with cause `DeadlineExceeded`.
  Ending it cancels the request; httpcore closes such a connection and gives its place in the pool back (checked with
  httpcore 1.0.9), so no connection is held longer than the deadline.
- **Self-healing.** Each lane counts the `hub_unreachable` failures in a row since its last verified answer; a lane
  without a failure for `QUIET_S` starts anew (an idle lane's old failure is no outage). Once a lane has failed
  `HEAL_FAILURES` times in a row for at least `HEAL_AFTER_S`, the client probes the hub on a fresh connection of its
  own (`PROBE_TARGET`, signed and verified like every request, `PROBE_DEADLINE_S`; any verified answer, also a
  refusal, means the hub answers), at most once per `PROBE_EVERY_S` and lane. When the probe gets an answer the lane's
  pool is the fault: the client builds the lane's pool anew, closes the old one (its requests in flight end as
  `hub_unreachable`; a send that still finds it closed has cause `ClientRebuilt`) and reports the event `rebuilt`; when
  the probe fails too the hub or the network is the fault and it reports `probe_failed` (nothing is rebuilt). A
  rebuild does not end the failures in a row - only an answer does -, so a lane that a rebuild did not help keeps
  counting and is rebuilt again a minute later. `on_event` receives the events (`HubEvent`; the daemon logs them and
  records the rebuild, `sync.runtime`).
- **Figures.** `stats()` names per lane the requests in flight, the connection bound, the failures in a row, the
  seconds since the first of them, and the counts of pool timeouts, deadlines and rebuilds (metrics
  `agent_runner_hub_*`, 08-monitoring.md section 3; alert `agent-runner-hub-unreachable`).

`contact` is the wall-clock time (Unix seconds) of the last answer that verified (a 2xx answer or a verified
refusal: the hub answered this device), initially the client's creation; the work VM lease reads it (`sync.lease`,
ADR-087 section 4). Wall-clock time, because a monotonic clock stands still while the host sleeps.

`hub_origin` is copied and adapted from the legacy `agent_cli.keys.hub_origin` (host line rules).
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import re
import secrets
import time
from collections.abc import AsyncGenerator, Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import cast
from urllib.parse import urlsplit

import httpx
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from agent_cli.keys import request_text, response_text
from agent_runner.encoding import b64u_decode, b64u_encode
from agent_runner.httpshare import AsyncClient
from agent_runner.sync.codes import HUB_ERROR_CODES

TIME_WINDOW_S = 120
NONCE_BYTES = 16
SIGNATURE_BYTES = 64
MAX_RESPONSE_BYTES = 8 * 1024 * 1024
"""Upper bound of an answer body (requests are at most 4 MiB, answers are smaller; pulls are paged)."""
REQUEST_TIMEOUT_S = 30.0
KEEPALIVE_EXPIRY_S = 2.0
"""Seconds an idle connection is reused: well below every server idle limit the runner meets (hub 120 s, common
defaults 5 s), with a margin far above a round trip, so the client closes before the server does."""
CONTROL = "control"
BULK = "bulk"
PROBE = "probe"
LANES = (CONTROL, BULK)
"""The pools of a client (module docstring): the requests that steer the device, and the large transfers."""
LANE_CONNECTIONS = {CONTROL: 100, BULK: 8, PROBE: 1}
LANE_IDLE_CONNECTIONS = {CONTROL: 20, BULK: 4, PROBE: 0}
"""Connection bounds per pool: `control` keeps httpx's defaults (100, 20 idle); `bulk` a few connections, enough for
the uploads and restores that run at the same time; the probe one connection that is never kept."""
BULK_BODY_BYTES = 64 * 1024
"""A request body above this goes through the `bulk` lane (an outbox batch, a context chunk, a large write)."""
_BULK_TARGET_RE = re.compile(r"/v1/device/contexts/[^/?]+/chunks/")
"""The chunks of a context: uploaded with a large body, downloaded with a large answer."""
CONTROL_DEADLINE_S = 60.0
"""Upper bound of one attempt of the `control` lane (twice `REQUEST_TIMEOUT_S`: the hub answers its requests within
one timeout, so only a connection that hangs or trickles reaches it)."""
BULK_DEADLINE_S = 300.0
"""Upper bound of one attempt of the `bulk` lane: an 8 MiB transfer at 28 KiB/s."""
HEAL_FAILURES = 10
HEAL_AFTER_S = 60.0
"""A lane is probed after this many `hub_unreachable` failures in a row that began at least this long ago."""
QUIET_S = 120.0
"""Failures in a row end when the lane had none for this long: a lane that is not used (the `bulk` lane at night)
says nothing about the hub, so one old failure never counts as a long outage."""
PROBE_EVERY_S = 60.0
PROBE_TARGET = "/v1/device/state"
PROBE_DEADLINE_S = 15.0
CLOSE_WAIT_S = 5.0
"""How long the client waits for an old pool to close after a rebuild (its connections may hang)."""
_STALE_ERRORS = (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError)
"""Transport errors of a connection the server closed under the request (no timeouts, no connect errors)."""
RETRY_AFTER_MAX_S = 3600
HUB_HEADERS = ("Agent-Hub-Key", "Agent-Hub-Time", "Agent-Hub-Signature")
_DEFAULT_PORTS = {"http": 80, "https": 443}
_WS_SCHEMES = {"http": "ws", "https": "wss"}
_HUB_KEY_ID_RE = re.compile(r"[a-z0-9-]{1,64}")
_TIME_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
_TARGET_RE = re.compile(r"/[!-~]*")
_CODE_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")


class HubTransportError(Exception):
    """The hub could not be reached or its answer did not verify; retry later. `reason` is a closed code."""

    def __init__(
        self,
        reason: str,
        *,
        status: int | None = None,
        claimed: str | None = None,
        reused: bool | None = None,
        cause: str | None = None,
        sent: bool | None = None,
    ) -> None:
        self.reason = reason
        self.status = status
        self.claimed = claimed
        self.reused = reused
        self.cause = cause
        self.sent = sent
        """`hub_unreachable`: whether the request began to go out (`_Trace.sent`), None when not told. A request that
        never went out cannot have reached the hub; one that did may have been carried out although its answer was
        lost (`github.budgets.exchange`)."""
        super().__init__(reason)

    def describe(self) -> str:
        """`reason=<code>[ reused=<yes|no>][ cause=<class>]` for log lines (no secret)."""
        parts = [f"reason={self.reason}"]
        if self.reused is not None:
            parts.append(f"reused={'yes' if self.reused else 'no'}")
        if self.cause is not None:
            parts.append(f"cause={self.cause}")
        return " ".join(parts)


class _StaleConnection(HubTransportError):
    """`hub_unreachable` on a reused connection before the answer began: the one case sent again."""


class HubRefusal(Exception):
    """A verified refusal of the hub: HTTP status, error code, optional `detail` and `Retry-After` seconds."""

    def __init__(
        self, status: int, code: str, detail: Mapping[str, object] | None = None, retry_after: int | None = None
    ) -> None:
        self.status = status
        self.code = code
        self.detail = dict(detail) if detail is not None else {}
        self.retry_after = retry_after
        super().__init__(f"{status} {code}")


@dataclass(frozen=True)
class HubOrigin:
    """Base URL (`scheme://host`), the signed host line and the WebSocket base URL of the hub."""

    base_url: str
    host: str
    ws_base_url: str


class _Trace:
    """Records the httpcore events of one attempt (the `trace` request extension of httpx)."""

    def __init__(self) -> None:
        self.events: set[str] = set()

    async def __call__(self, name: str, _info: Mapping[str, object]) -> None:
        self.events.add(name)

    @property
    def reused(self) -> bool | None:
        """True when the request was written on a pooled connection, None when the transport reported nothing."""
        if "http11.send_request_headers.started" not in self.events:
            return None
        return not any(name.startswith("connection.connect_") for name in self.events)

    @property
    def answered(self) -> bool:
        return "http11.receive_response_headers.complete" in self.events

    @property
    def sent(self) -> bool:
        """True once the request's headers began to go out (HTTP/1.1 or HTTP/2): from then on the hub may carry it
        out, whatever happens to its answer."""
        return any(name.endswith("send_request_headers.started") for name in self.events)


@dataclass(frozen=True)
class SignedRequest:
    headers: dict[str, str]
    nonce: str
    agent_time: str


@dataclass(frozen=True)
class HubEvent:
    """A step of the self-healing of a lane (module docstring): `rebuilt` (the probe got an answer, the lane's pool was
    built anew) or `probe_failed` (the hub did not answer a fresh connection either)."""

    kind: str
    lane: str
    failures: int
    """`hub_unreachable` failures in a row of the lane before the probe."""
    seconds: float
    """Seconds since the first of them."""
    cause: str
    """The class of the last failure (`PoolTimeout`, `DeadlineExceeded`, ...); for `probe_failed` the probe's."""


@dataclass(frozen=True)
class LaneStats:
    """The figures of one lane (`HubClient.stats`, metrics `agent_runner_hub_*`)."""

    lane: str
    in_flight: int
    max_connections: int
    failure_streak: int
    unreachable_s: float
    """Seconds since the first `hub_unreachable` failure in a row, 0 after a verified answer or `QUIET_S` without a
    failure."""
    pool_timeouts: int
    deadlines: int
    rebuilds: int


class _Lane:
    """One pool of the client with its counts (module docstring)."""

    def __init__(self, name: str, client: httpx.AsyncClient, deadline: float) -> None:
        self.name = name
        self.client = client
        self.deadline = deadline
        self.in_flight = 0
        self.streak = 0
        self.since = 0.0
        """Clock time of the first failure in a row (valid while `last` is set)."""
        self.last: float | None = None
        """Clock time of the latest failure in a row; None after a verified answer."""
        self.cause = ""
        self.pool_timeouts = 0
        self.deadlines = 0
        self.rebuilds = 0
        self.probe_due = 0.0
        self.healing = False

    def answered(self) -> None:
        """A verified answer (or a quiet time, `QUIET_S`): the failures in a row end."""
        self.streak = 0
        self.last = None

    def quiet(self, now: float) -> bool:
        """Whether the lane has no current failures in a row (none, or none within `QUIET_S`)."""
        return self.last is None or now - self.last > QUIET_S


class _Borrowed(httpx.AsyncBaseTransport):
    """An injected transport shared by the pools of one client: closing a pool leaves it open (the client closes it
    once, in `aclose`)."""

    def __init__(self, inner: httpx.AsyncBaseTransport) -> None:
        self.inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        return None


def lane_of(target: str, raw: bytes) -> str:
    """`bulk` for a body above `BULK_BODY_BYTES` and the chunks of a context, `control` for everything else."""
    if len(raw) > BULK_BODY_BYTES or _BULK_TARGET_RE.match(target):
        return BULK
    return CONTROL


def hub_origin(hub_url: str) -> HubOrigin:
    """The origin of the configured hub URL (no user information, path, query or fragment; ValueError otherwise).

    The host line is the lower-case host, an IPv6 address in brackets, followed by `:port` only when the port is not
    the default of the scheme (the hub builds the same line from its public URL).
    """
    parts = urlsplit(hub_url)
    if parts.scheme not in _DEFAULT_PORTS or "@" in parts.netloc or parts.query or parts.fragment:
        raise ValueError("hub URL must be http(s)://host[:port]")
    if parts.path not in ("", "/") or "?" in hub_url or "#" in hub_url:
        raise ValueError("hub URL must not carry a path, query or fragment")
    url = httpx.URL(f"{parts.scheme}://{parts.netloc}/")
    host = url.raw_host.decode("ascii").lower()
    if host == "":
        raise ValueError("hub URL has no host")
    if ":" in host:
        host = f"[{host}]"
    if url.port is not None and url.port != _DEFAULT_PORTS[parts.scheme]:
        host = f"{host}:{url.port}"
    return HubOrigin(
        base_url=f"{parts.scheme}://{host}", host=host, ws_base_url=f"{_WS_SCHEMES[parts.scheme]}://{host}"
    )


def format_time(seconds: float) -> str:
    """`YYYY-MM-DDTHH:MM:SSZ` of a Unix time (whole seconds)."""
    return datetime.fromtimestamp(int(seconds), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(text: str) -> float | None:
    """Unix seconds of `YYYY-MM-DDTHH:MM:SSZ`, None for anything else."""
    if not _TIME_RE.fullmatch(text):
        return None
    try:
        moment = datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
    except ValueError:
        return None
    return moment.timestamp()


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def encode_body(body: object) -> bytes:
    """Compact UTF-8 JSON with sorted keys: the same value always gives the same bytes, also after a round trip
    through `jsonb` (which reorders keys), so a retried sealed event is sent byte for byte as before."""
    return json.dumps(body, separators=(",", ":"), ensure_ascii=False, allow_nan=False, sort_keys=True).encode("utf-8")


def _error_code(body: bytes) -> tuple[str, dict[str, object]] | None:
    """`(error, detail)` of an error body `{"error": code[, "detail": {...}]}` with a well-formed code."""
    try:
        data = json.loads(body)
    except (ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or "error" not in data or not set(data) <= {"error", "detail"}:
        return None
    code, detail = data["error"], data.get("detail", {})
    if not isinstance(code, str) or not _CODE_RE.fullmatch(code) or not isinstance(detail, dict):
        return None
    return code, detail


def _retry_after(headers: httpx.Headers) -> int | None:
    value = headers.get("retry-after", "")
    if not value.isascii() or not value.isdigit():
        return None
    return min(max(int(value), 1), RETRY_AFTER_MAX_S)


class Signer:
    """Signs requests with the device key (`device.<32 hex>`) for one hub host line."""

    def __init__(self, *, key_id: str, signing_key: Ed25519PrivateKey, host: str, wall: Callable[[], float]) -> None:
        self.key_id = key_id
        self._key = signing_key
        self.host = host
        self.wall = wall

    def sign(self, method: str, target: str, body: bytes) -> SignedRequest:
        if not _TARGET_RE.fullmatch(target):
            raise ValueError("request target must be a visible-ASCII absolute path")
        agent_time = format_time(self.wall())
        nonce = b64u_encode(secrets.token_bytes(NONCE_BYTES))
        text = request_text(self.key_id, method, self.host, target, agent_time, nonce, sha256_hex(body))
        signature = b64u_encode(self._key.sign(text.encode("utf-8")))
        headers = {
            "Agent-Key": self.key_id,
            "Agent-Time": agent_time,
            "Agent-Nonce": nonce,
            "Agent-Signature": signature,
        }
        return SignedRequest(headers=headers, nonce=nonce, agent_time=agent_time)


def verify_answer(
    hub_key: Ed25519PublicKey,
    signed: SignedRequest,
    key_id: str,
    *,
    status: int,
    headers: httpx.Headers,
    body: bytes,
    now: float,
) -> None:
    """Accept an answer only when the pinned hub key signed it for this request within the time window."""
    if not any(headers.get_list(name) for name in HUB_HEADERS):
        claimed = _error_code(body) if status >= 400 else None
        raise HubTransportError("response_unsigned", status=status, claimed=None if claimed is None else claimed[0])
    values: dict[str, str] = {}
    for name in HUB_HEADERS:
        found = headers.get_list(name)
        if len(found) != 1:
            raise HubTransportError("response_header_invalid", status=status)
        values[name] = found[0]
    hub_time = values["Agent-Hub-Time"]
    hub_seconds = parse_time(hub_time)
    if not _HUB_KEY_ID_RE.fullmatch(values["Agent-Hub-Key"]) or hub_seconds is None:
        raise HubTransportError("response_header_invalid", status=status)
    try:
        signature = b64u_decode(values["Agent-Hub-Signature"])
    except ValueError:
        signature = b""
    if len(signature) != SIGNATURE_BYTES:
        raise HubTransportError("response_header_invalid", status=status)
    text = response_text(key_id, signed.nonce, signed.agent_time, status, hub_time, sha256_hex(body))
    try:
        hub_key.verify(signature, text.encode("utf-8"))
    except InvalidSignature:
        raise HubTransportError("response_signature_invalid", status=status) from None
    if abs(hub_seconds - now) > TIME_WINDOW_S:
        raise HubTransportError("response_time_skew", status=status)


class HubClient:
    """Signed requests to the hub with verified answers; `request` returns the JSON object of a 2xx answer."""

    def __init__(
        self,
        *,
        hub_url: str,
        key_id: str,
        signing_key: Ed25519PrivateKey,
        hub_key: bytes,
        transport: httpx.AsyncBaseTransport | None = None,
        wall: Callable[[], float] = time.time,
        timeout: float | httpx.Timeout = REQUEST_TIMEOUT_S,
        max_response_bytes: int = MAX_RESPONSE_BYTES,
        keepalive_expiry: float = KEEPALIVE_EXPIRY_S,
        deadlines: Mapping[str, float] | None = None,
        heal_failures: int = HEAL_FAILURES,
        heal_after_s: float = HEAL_AFTER_S,
        probe_every_s: float = PROBE_EVERY_S,
        probe_deadline_s: float = PROBE_DEADLINE_S,
        clock: Callable[[], float] = time.monotonic,
        on_event: Callable[[HubEvent], Awaitable[None]] | None = None,
    ) -> None:
        self.origin = hub_origin(hub_url)
        self.unsigned_headers: dict[str, str] = {}
        """Headers every request carries beside its signed ones: facts for the hub that prove nothing."""
        self.contact = wall()
        """Wall-clock time of the last verified answer (module docstring)."""
        self.signer = Signer(key_id=key_id, signing_key=signing_key, host=self.origin.host, wall=wall)
        self._hub_key = Ed25519PublicKey.from_public_bytes(hub_key)
        self._max = max_response_bytes
        self._transport = transport
        self._timeout = timeout
        self._keepalive = keepalive_expiry
        self._heal_failures = heal_failures
        self._heal_after_s = heal_after_s
        self._probe_every_s = probe_every_s
        self._probe_deadline_s = probe_deadline_s
        self._clock = clock
        self._on_event = on_event
        self._retiring: set[asyncio.Future[None]] = set()
        limits = {CONTROL: CONTROL_DEADLINE_S, BULK: BULK_DEADLINE_S, **(deadlines or {})}
        self._lanes = {name: _Lane(name, self._new_client(name), limits[name]) for name in LANES}

    def _new_client(self, lane: str) -> httpx.AsyncClient:
        """A pool of its own for `lane` (`control`, `bulk`, or the probe's one connection)."""
        return AsyncClient(
            transport=None if self._transport is None else _Borrowed(self._transport),
            follow_redirects=False,
            timeout=self._timeout,
            trust_env=False,
            limits=httpx.Limits(
                max_connections=LANE_CONNECTIONS[lane],
                max_keepalive_connections=LANE_IDLE_CONNECTIONS[lane],
                keepalive_expiry=self._keepalive,
            ),
        )

    @property
    def key_id(self) -> str:
        return self.signer.key_id

    @property
    def _client(self) -> httpx.AsyncClient:
        """The pool of the `control` lane."""
        return self._lanes[CONTROL].client

    def stats(self) -> tuple[LaneStats, ...]:
        """The figures of every lane (module docstring), in the order of `LANES`."""
        now = self._clock()
        return tuple(
            LaneStats(
                lane=lane.name,
                in_flight=lane.in_flight,
                max_connections=LANE_CONNECTIONS[lane.name],
                failure_streak=0 if lane.quiet(now) else lane.streak,
                unreachable_s=0.0 if lane.quiet(now) else round(max(now - lane.since, 0.0), 3),
                pool_timeouts=lane.pool_timeouts,
                deadlines=lane.deadlines,
                rebuilds=lane.rebuilds,
            )
            for lane in self._lanes.values()
        )

    async def aclose(self) -> None:
        if self._retiring:  # an old pool still closing and its report (`_heal`)
            await asyncio.gather(*self._retiring, return_exceptions=True)
        for lane in self._lanes.values():
            await lane.client.aclose()
        if self._transport is not None:
            await self._transport.aclose()

    @staticmethod
    async def _close_quietly(client: httpx.AsyncClient) -> None:
        """Close a pool that is no longer used, at most `CLOSE_WAIT_S`; its failure changes nothing."""
        with contextlib.suppress(Exception):
            async with asyncio.timeout(CLOSE_WAIT_S):
                await client.aclose()

    async def _read(self, response: httpx.Response) -> bytes:
        if "content-encoding" in response.headers:
            raise HubTransportError("response_encoded", status=response.status_code)
        chunks: list[bytes] = []
        size = 0
        # closed here, also when the answer is too large: a generator left open is closed later by a task of the event
        # loop, which a synchronous caller (`agent_platform.hub.AgentClient`) never runs (HOT-29: "Task was destroyed
        # but it is pending!" before the tool's JSON)
        # typed as an iterator, an asynchronous generator at run time
        stream = cast(AsyncGenerator[bytes, None], response.aiter_raw())
        async with contextlib.aclosing(stream) as raw:
            async for chunk in raw:
                size += len(chunk)
                if size > self._max:
                    raise HubTransportError("response_too_large", status=response.status_code)
                chunks.append(chunk)
        return b"".join(chunks)

    async def _send(
        self, method: str, target: str, raw: bytes, json_body: bool
    ) -> tuple[SignedRequest, int, httpx.Headers, bytes]:
        """One attempt on the request's lane within the lane's deadline: sign, send and read;
        `HubTransportError("hub_unreachable")` with `reused` and `cause`."""
        signed = self.signer.sign(method, target, raw)
        headers = {**self.unsigned_headers, **signed.headers, "Accept-Encoding": "identity"}
        if json_body:
            headers["Content-Type"] = "application/json"
        lane = self._lanes[lane_of(target, raw)]
        client = lane.client
        trace = _Trace()
        request = client.build_request(
            method, self.origin.base_url + target, headers=headers, content=raw, extensions={"trace": trace}
        )
        lane.in_flight += 1
        try:
            async with asyncio.timeout(lane.deadline):
                response = await client.send(request, stream=True)
                try:
                    status = response.status_code
                    answer = await self._read(response)
                finally:
                    await response.aclose()
        except httpx.HTTPError as error:
            if isinstance(error, httpx.PoolTimeout):
                lane.pool_timeouts += 1
            stale = isinstance(error, _STALE_ERRORS) and trace.reused is True and not trace.answered
            kind = _StaleConnection if stale else HubTransportError
            raise kind("hub_unreachable", reused=trace.reused, cause=type(error).__name__, sent=trace.sent) from None
        except TimeoutError:
            lane.deadlines += 1
            raise HubTransportError(
                "hub_unreachable", reused=trace.reused, cause="DeadlineExceeded", sent=trace.sent
            ) from None
        except RuntimeError:
            if not client.is_closed:
                raise
            # the lane's pool was built anew while this request waited for it (`_heal`)
            raise HubTransportError(
                "hub_unreachable", reused=trace.reused, cause="ClientRebuilt", sent=trace.sent
            ) from None
        finally:
            lane.in_flight -= 1
        return signed, status, response.headers, answer

    async def request(self, method: str, target: str, body: object | None = None) -> dict[str, object]:
        """Send one signed request; the verified JSON object of a 2xx answer, `HubRefusal` or `HubTransportError`.

        A request that failed on a reused connection before its answer began is sent once more (module docstring).
        A `hub_unreachable` failure counts towards the self-healing of the request's lane, a verified answer ends the
        lane's failures in a row.
        """
        raw = b"" if body is None else encode_body(body)
        lane = self._lanes[lane_of(target, raw)]
        try:
            try:
                signed, status, headers, answer = await self._send(method, target, raw, body is not None)
            except _StaleConnection:
                try:
                    signed, status, headers, answer = await self._send(method, target, raw, body is not None)
                except HubTransportError as repeated:
                    # a stale attempt always went out (`reused` needs its headers started): the hub may have it
                    repeated.sent = True
                    raise
        except HubTransportError as failed:
            await self._failed(lane, failed)
            raise
        verify_answer(
            self._hub_key,
            signed,
            self.key_id,
            status=status,
            headers=headers,
            body=answer,
            now=self.signer.wall(),
        )
        self.contact = self.signer.wall()
        lane.answered()
        if 300 <= status < 400:
            raise HubTransportError("redirect_refused", status=status)
        if status >= 400:
            refusal = _error_code(answer)
            if refusal is None or refusal[0] not in HUB_ERROR_CODES:
                raise HubTransportError("response_invalid", status=status)
            raise HubRefusal(status, refusal[0], refusal[1], _retry_after(headers))
        try:
            data = json.loads(answer)
        except (ValueError, RecursionError):
            data = None
        if not isinstance(data, dict) or not 200 <= status < 300:
            raise HubTransportError("response_invalid", status=status)
        return data

    # -- self-healing (module docstring) ------------------------------------------------------------------------------

    async def _failed(self, lane: _Lane, failed: HubTransportError) -> None:
        """Count a `hub_unreachable` failure of `lane`; probe and heal the lane once it is due."""
        if failed.reason != "hub_unreachable":
            return
        now = self._clock()
        if lane.quiet(now):  # the first failure in a row, or the first after a quiet time (`QUIET_S`)
            lane.answered()
            lane.since = now
        lane.last = now
        lane.streak += 1
        lane.cause = failed.cause or "unknown"
        if (
            lane.healing
            or lane.streak < self._heal_failures
            or now - lane.since < self._heal_after_s
            or now < lane.probe_due
        ):
            return
        lane.healing = True
        lane.probe_due = now + self._probe_every_s
        try:
            await self._heal(lane, now - lane.since)
        finally:
            lane.healing = False

    async def _heal(self, lane: _Lane, seconds: float) -> None:
        """Probe the hub on a fresh connection; build the lane's pool anew when it answers (module docstring).

        A rebuild does not end the lane's failures in a row: only a verified answer of a lane request does, so a lane
        whose new pools fail as well keeps counting its time (alert `agent-runner-hub-unreachable`) and is rebuilt
        again after `PROBE_EVERY_S`. Closing the old pool and reporting the event run in a task of the client that a
        cancelled request (a hedged push's slower copy, the daemon's shutdown) does not end; `aclose` waits for it."""
        failures, cause = lane.streak, lane.cause
        refused = await self._probe()
        if refused is not None:
            await self._report(HubEvent("probe_failed", lane.name, failures, seconds, refused))
            return
        old = lane.client
        lane.client = self._new_client(lane.name)
        lane.rebuilds += 1
        retire = asyncio.ensure_future(self._retire(old, HubEvent("rebuilt", lane.name, failures, seconds, cause)))
        self._retiring.add(retire)
        retire.add_done_callback(self._retiring.discard)
        await asyncio.shield(retire)

    async def _retire(self, old: httpx.AsyncClient, event: HubEvent) -> None:
        """Close the replaced pool (its requests in flight end) and report the rebuild."""
        await self._close_quietly(old)
        await self._report(event)

    async def _probe(self) -> str | None:
        """None when the hub gave a verified answer (also a refusal) to `GET PROBE_TARGET` on a connection of its own
        within `PROBE_DEADLINE_S`, else the cause of the failure."""
        client = self._new_client(PROBE)
        signed = self.signer.sign("GET", PROBE_TARGET, b"")
        headers = {**signed.headers, "Accept-Encoding": "identity"}
        try:
            async with asyncio.timeout(self._probe_deadline_s):
                response = await client.send(
                    client.build_request("GET", self.origin.base_url + PROBE_TARGET, headers=headers), stream=True
                )
                try:
                    answer = await self._read(response)
                finally:
                    await response.aclose()
            verify_answer(
                self._hub_key,
                signed,
                self.key_id,
                status=response.status_code,
                headers=response.headers,
                body=answer,
                now=self.signer.wall(),
            )
        except httpx.HTTPError as error:
            return type(error).__name__
        except TimeoutError:
            return "DeadlineExceeded"
        except HubTransportError as error:
            return error.reason
        finally:
            await self._close_quietly(client)
        self.contact = self.signer.wall()
        return None

    async def _report(self, event: HubEvent) -> None:
        """Hand an event to `on_event`; its failure never ends the request that healed the lane."""
        if self._on_event is None:
            return
        with contextlib.suppress(Exception):
            await self._on_event(event)
