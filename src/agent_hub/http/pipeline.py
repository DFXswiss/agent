"""The request pipeline of the hub (03-api.md section 1): one ASGI middleware in front of every route.

For an HTTP request it

1. finds the route and its declaration (`agent_hub.http.routing`); a request without a route is handled like an
   anonymous route (`404 not_found` from the router),
2. parses the signature headers (`auth/gate.py`) and applies, on API paths, the anonymous rate limit to unsigned and
   enrolment requests (the class the route declares, `RouteSpec.anon_limit`: `webhook` for GitHub's deliveries) and
   the failed-signature limit of the source to signed ones, before the body is read (the
   source is the peer address, or the client a trusted reverse proxy names: `agent_hub.http.forwarded`),
3. reads the body within the route's limit (1 MiB, 4 MiB for event batches; `413 size_exceeded`) and refuses a
   `Content-Encoding` (`400 request_invalid`: the body hash covers the bytes as sent),
4. runs the signature gate (a failed attempt counts against the source's failed-signature limit), then the limit of
   the key, and refuses query parameters the route does not declare (`400 request_invalid`, API paths),
5. enforces the route's authentication class (`401 signature_missing` without a signature, `403 forbidden` for the
   wrong kind of key) and, while the feature `step_confirmation` is on, the person's step confirmation of an agent's
   request on a step of the person (`step_gated`, `agent_hub.stepconfirm.gate`: admitted once with the person's
   confirmation of exactly that request, else `403 confirmation_required`), and refuses an orchestrator's write on a
   task or a pull request another orchestrator of the user leads (`agent_hub.orchestration.gate`: `409 conflict`; the
   route's own transactions repeat that check),
6. calls the route with the body replayed, signs every non-streaming response to a signed request with
   `agent-response-v1`, answers an exception of the route with `503 unavailable` (never its text),
7. records the read of an authenticated `GET` with a `read_resource` before its answer leaves the hub (the first read
   of a key in its window is written, repeats are counted: `agent_hub.http.readlog`; a read that cannot be recorded
   is answered `503 unavailable` instead),
8. settles the audit of a write (`POST`, `PUT`, `PATCH`, `DELETE`) before its answer leaves the hub: the route ran
   under `agent_hub.audit.recorder.recording()`, and `agent_hub.http.writelog.settle` adds `request.write` or
   `request.refused` when the route's committed rows do not record the outcome. A write refused after its principal
   was known (wrong key kind, an undeclared query parameter) is settled the same way; one refused before (signature,
   limits, body) or answered `429` is not (ADR-063 section 1).

A `HEAD` request passes the steps of its `GET` (the router registers `HEAD` with every `GET` route). Its answer is
the status and headers of the `GET` without a body: the route stops after its response start (a `FileResponse` does
not read its file, a stream is not followed and its response releases it), and a held response is released with an
empty body.

A WebSocket upgrade passes steps 1, 2, 4 and 5 and is closed with code 1008 when it fails; streams are never
response-signed.
"""

from __future__ import annotations

import asyncio
import logging
from functools import partial
from typing import cast
from urllib.parse import parse_qsl
from uuid import UUID

from fastapi import FastAPI
from fastapi.dependencies.models import Dependant
from fastapi.routing import APIRoute, APIWebSocketRoute
from starlette.routing import BaseRoute
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from agent_hub.agents.keys import touch
from agent_hub.agents.scope import ACTIVE, agent_allowed, needs_confirmation, session_paired, steps_confirmable
from agent_hub.agents.store import source_key
from agent_hub.audit.chain import ACTING_AGENT, rechecked
from agent_hub.audit.recorder import Recording, recording
from agent_hub.auth.gate import PendingSignature, SignedHeaders, response_headers, signed_headers, verify_request
from agent_hub.auth.keys import AGENT_PREFIX, ANONYMOUS, DEVICE_PREFIX, SESSION_PREFIX, Principal
from agent_hub.clock import epoch_seconds
from agent_hub.errors import INTERNAL_ERROR, HubError, error_bytes
from agent_hub.features import OFF, STEP_CONFIRMATION, Switches
from agent_hub.http import timing
from agent_hub.http.context import PENDING_KEY, PRINCIPAL_KEY, ROUTE_AUTH_KEY, SIGNED_KEY, HubContext
from agent_hub.http.forwarded import client_address
from agent_hub.http.headers import json_response_messages
from agent_hub.http.readlog import DEFERRED_KEY, Deferred, query_key, read_row
from agent_hub.http.routing import (
    API_PREFIX,
    MATCH_KEY,
    REQUEST_BODY_BYTES,
    RouteIndex,
    RouteMatch,
    RouteSpec,
    off_parameters,
)
from agent_hub.http.writelog import WRITE_METHODS, error_code, guard_row, settle
from agent_hub.notifications.rules import publish_rows_async
from agent_hub.orchestration.gate import GUARDED, Recheck
from agent_hub.orchestration.gate import check as check_lead
from agent_hub.orchestration.gate import committed as lead_told
from agent_hub.orchestration.holder import holder_of
from agent_hub.stepconfirm.gate import BODY_KEY, USED_KEY, Outcome, Step, admit
from agent_hub.stepconfirm.gate import raw_path as step_raw_path
from agent_hub.stream.publish import UNUSABLE, hint

LOG = logging.getLogger("agent_hub.http")
UNROUTED = RouteSpec(auth="anon", rights=("anon",), read_resource=None, max_body=REQUEST_BODY_BYTES, streaming=False)
REQUIRED_KIND = {"browser": "session", "device": "device", "agent": "agent", "root": "root"}
POLICY_VIOLATION = 1008
SOURCE_KEY = "agent_hub.source"
STEP_GATED_KEY = "agent_hub.step_gated"
"""Whether the person's step confirmation decides the request (`step_gated`); its gate runs after the query check."""
_QUERY_NAMES: dict[int, frozenset[str]] = {}


def route_path(route: BaseRoute | None) -> str | None:
    """The path template of a matched route (`/v1/orgs/{org}`), None without a route."""
    return route.path if isinstance(route, APIRoute | APIWebSocketRoute) else None


def route_kind(spec: RouteSpec) -> str:
    """The kind of a route's requests for their timing (`agent_hub.http.timing.KINDS`): `stream` for a streaming
    response, `long_poll` for a route that holds the request (`RouteSpec.long_poll`), else `plain`."""
    if spec.streaming:
        return "stream"
    return "long_poll" if spec.long_poll else "plain"


def acting_agent(principal: Principal) -> UUID | None:
    """The agent ID of an agent principal (written into every audit row of its request, ADR-056), else None."""
    agent = principal.attributes.get("agent_id") if principal.kind == "agent" else None
    return agent if isinstance(agent, UUID) else None


class HeadAnswered(Exception):
    """A `HEAD` request was answered with the response start of its route; the route is stopped."""


class ClientGone(Exception):
    """The client disconnected while the body was read."""


class ReadNotRecorded(Exception):
    """The read log could not record a read: the answer must not leave the hub."""


def key_kind(key_id: str) -> str:
    """The rate-limit class of a key ID (03-api.md section 1)."""
    if key_id.startswith(DEVICE_PREFIX):
        return "device"
    if key_id.startswith(AGENT_PREFIX):
        return "agent"
    return "session" if key_id.startswith(SESSION_PREFIX) else "root"


def check_auth(
    spec: RouteSpec,
    principal: Principal,
    *,
    signed: bool,
    method: str = "GET",
    path: str | None = None,
    confirmed_steps: bool = False,
) -> None:
    """The authentication class of the route (the right itself is checked by the area's handler).

    An active agent (ADR-056) passes every route a browser session of its user passes, except the WebAuthn
    ceremonies (`agent_hub.agents.scope`); `confirmed_steps`: the person's step confirmation decides the request
    (`step_gated`), so an agent paired to a session is not refused its step here."""
    if principal.kind == "agent":
        state = principal.attributes.get("state")
        in_session = session_paired(principal)
        if not agent_allowed(
            method, path or "", spec.auth, state, in_session=in_session, confirmed_steps=confirmed_steps
        ):
            raise HubError("forbidden")
        return
    if spec.auth == "anon" or (spec.auth == "device_enroll" and signed):
        return
    if spec.auth == "anon_or_browser":
        if principal.kind not in ("anonymous", "session"):
            raise HubError("forbidden")
        return
    if principal.kind == REQUIRED_KIND.get(spec.auth):
        return
    raise HubError("signature_missing" if principal.kind == "anonymous" else "forbidden")


def step_gated(switches: Switches, spec: RouteSpec, principal: Principal, method: str, path: str | None) -> bool:
    """Whether the person's step confirmation decides this request (ADR-1750 gap G1, `agent_hub.stepconfirm.gate`):
    the feature `step_confirmation` is on, the principal is an active agent of its user (a local agent or the hosted
    orchestrator, `scope.steps_confirmable`) and the route is a step of the person (`scope.needs_confirmation`)."""
    return (
        principal.kind == "agent"
        and principal.attributes.get("state") == ACTIVE
        and path is not None
        and switches.enabled(STEP_CONFIRMATION)
        and needs_confirmation("GET" if method == "HEAD" else method, path, spec.auth)
        and steps_confirmable(principal)
    )


def query_names(route: BaseRoute) -> frozenset[str]:
    """The query parameters a route declares (its own and those of its dependencies)."""
    names = _QUERY_NAMES.get(id(route))
    if names is None:
        found: set[str] = set()
        pending: list[Dependant] = [route.dependant] if isinstance(route, APIRoute | APIWebSocketRoute) else []
        while pending:
            dependant = pending.pop()
            found.update(param.alias for param in dependant.query_params)
            pending.extend(dependant.dependencies)
        names = frozenset(found)
        _QUERY_NAMES[id(route)] = names
    return names


def check_query(route: BaseRoute | None, scope: Scope, switches: Switches = OFF) -> None:
    """03-api.md section 1: an unknown query parameter of an API request is `400 request_invalid`. Only an API route
    declares parameters: an API path that no API route serves is matched by the catch-all of the web build
    (`agent_hub.static_routes.not_found_page`), which answers `404 not_found` whatever the query says - an unknown
    route has no parameters a request could get wrong, and a route of a feature that is switched off (ADR-906
    section 11) answers exactly like a route that never existed. A parameter a route declares for a feature
    (`RouteSpec.query_features`) is no parameter of the route while that feature is off for `switches` (by default
    every feature is off): it is refused here, before the route runs, like any name the route does not have."""
    if route is None or not scope["path"].startswith(API_PREFIX):
        return
    if not str(route_path(route)).startswith(API_PREFIX):
        return
    sent = {name for name, _ in parse_qsl(scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True)}
    if not sent <= query_names(route) - off_parameters(route, switches):
        raise HubError("request_invalid")


def _content_length(scope: Scope, limit: int) -> None:
    for name, value in scope["headers"]:
        lowered = name.lower()
        if lowered == b"content-encoding":
            raise HubError("request_invalid")
        if lowered == b"content-length":
            if not value.isdigit():
                raise HubError("request_invalid")
            if int(value) > limit:
                raise HubError("size_exceeded", status=413)


async def read_body(scope: Scope, receive: Receive, limit: int) -> bytes:
    """The whole request body within `limit` bytes."""
    _content_length(scope, limit)
    body = bytearray()
    while True:
        message = await receive()
        if message["type"] != "http.request":
            raise ClientGone
        body += message.get("body", b"")
        if len(body) > limit:
            raise HubError("size_exceeded", status=413)
        if not message.get("more_body", False):
            return bytes(body)


def prepend(first: Message, receive: Receive) -> Receive:
    """A `receive` that yields `first` once, then the client's further messages (disconnect)."""
    sent = False

    async def receive_again() -> Message:
        nonlocal sent
        if not sent:
            sent = True
            return first
        return await receive()

    return receive_again


def single_query(scope: Scope) -> dict[str, str]:
    """The query parameters that occur exactly once (a repeated one names nothing for the audit)."""
    pairs = parse_qsl(scope.get("query_string", b"").decode("latin-1"))
    names = [name for name, _ in pairs]
    return {name: value for name, value in pairs if names.count(name) == 1}


def peer_address(scope: Scope) -> str:
    """The peer address of the connection."""
    client = scope.get("client")
    return str(client[0]) if client else "unknown"


def resolve_source(context: HubContext, scope: Scope) -> None:
    """Find the source address of the request once, before any limit (`agent_hub.http.forwarded`)."""
    config = context.config
    scope[SOURCE_KEY] = client_address(
        peer_address(scope), scope.get("headers", []), config.trusted_proxies, config.forwarded_header
    )


def source_address(scope: Scope) -> str:
    """The source address of the request: as the pipeline resolved it (a forwarding header only from a trusted
    proxy), the peer address otherwise."""
    return str(scope.get(SOURCE_KEY) or peer_address(scope))


def limit_source(scope: Scope) -> str:
    """The identity of the per-source limits (anonymous, failed signatures, recovery begin): the source address,
    an IPv6 source by its /64 network (`agents.store.source_key`, as the per-source limit of pairings)."""
    return source_key(source_address(scope))


def contains(error: BaseException, kind: type[BaseException]) -> bool:
    """Whether `error` is a `kind`, was raised from one or groups one (Starlette re-raises an exception of a route as
    another one `from` it, or inside an exception group); an exception merely raised while one was handled is not."""
    seen: set[int] = set()
    pending: list[BaseException] = [error]
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, kind):
            return True
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        if current.__cause__ is not None:
            pending.append(current.__cause__)
    return False


class HubPipeline:
    """ASGI middleware implementing the pipeline; `hub` is the FastAPI app whose routes and context it uses."""

    def __init__(self, app: ASGIApp, hub: FastAPI) -> None:
        self.app = app
        self.hub = hub
        self.routes = RouteIndex(hub.router.routes)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            await self._http(scope, receive, send)
        elif scope["type"] == "websocket":
            await self._websocket(scope, receive, send)
        else:
            await self.app(scope, receive, send)

    def _limit(self, context: HubContext, kind: str, identity: str) -> None:
        retry_after = context.limiter.hit(kind, identity)
        if retry_after is not None:
            raise HubError("rate_limited", headers={"Retry-After": str(retry_after)})

    def _precheck(self, context: HubContext, scope: Scope, spec: RouteSpec, signed: SignedHeaders | None) -> None:
        """Checks before the body is read: the anonymous limit of the source (taken by unsigned and enrolment
        requests), the failed-signature limit of the source (a source whose signatures failed 30 times in a minute
        gets no further gate work) and the authentication class of an unsigned request."""
        if scope["path"].startswith(API_PREFIX):
            source = limit_source(scope)
            if signed is None or spec.auth == "device_enroll":
                self._limit(context, spec.anon_limit, source)
            else:
                retry_after = context.limiter.blocked("failed", source)
                if retry_after is not None:
                    raise HubError("rate_limited", headers={"Retry-After": str(retry_after)})
        if signed is None:
            check_auth(spec, ANONYMOUS, signed=False)

    async def _authenticate(
        self,
        context: HubContext,
        scope: Scope,
        spec: RouteSpec,
        signed: SignedHeaders | None,
        body: bytes,
        *,
        path: str | None,
    ) -> Principal:
        if signed is None:
            return ANONYMOUS
        if spec.auth == "device_enroll":
            scope[PENDING_KEY] = PendingSignature(signed=signed, body=body)
            return ANONYMOUS
        try:
            principal = await verify_request(context, context.resolvers, scope, signed, body)
        except HubError:
            if scope["path"].startswith(API_PREFIX):
                key_id = signed.key_id
                if scope.get(SIGNED_KEY) is signed:
                    # a refusal after a verified signature (`key_revoked`) is no failed signature of the source, but
                    # it counts against the key's own limit (its holder gets no more answers than before)
                    self._limit(context, key_kind(key_id), key_id)
                    if scope["type"] == "websocket" and key_id.startswith(DEVICE_PREFIX):
                        hint(UUID(hex=key_id.removeprefix(DEVICE_PREFIX)), UNUSABLE)  # its relayed streams end
                else:
                    self._limit(context, "failed", limit_source(scope))
            raise
        scope[SIGNED_KEY] = signed
        self._limit(context, principal.kind, str(principal.key_id))
        scope[PRINCIPAL_KEY] = principal  # known from here on: a refusal of a write is audited (ADR-063)
        method = scope.get("method", "GET")
        gated = step_gated(context.config.features, spec, principal, method, path)
        check_auth(spec, principal, signed=True, method=method, path=path, confirmed_steps=gated)
        scope[STEP_GATED_KEY] = gated
        agent = acting_agent(principal)
        if agent is not None and principal.attributes.get("state") == "active":
            # the use of an agent is recorded only for a verified signature (review L2, decisions KOR-24)
            await asyncio.to_thread(touch, context, agent)
        return principal

    async def _confirm_step(
        self, context: HubContext, scope: Scope, spec: RouteSpec, principal: Principal, body: bytes, *, path: str
    ) -> None:
        """The person's step confirmation of an agent's request on a step of the person (`step_gated`), before the
        route runs: admitted once with a confirmed one, else refused (`agent_hub.stepconfirm.gate.admit`). An account
        without a passkey keeps the gate without the feature (`check_auth` without `confirmed_steps`)."""
        method = str(scope.get("method", "GET"))
        step = Step.of(method, path, step_raw_path(scope), bytes(scope.get("query_string", b"")), body)
        user, agent = cast(UUID, principal.principal_id), cast(UUID, acting_agent(principal))
        outcome = await asyncio.to_thread(admit, context, user, agent, step, partial(scope.__setitem__, USED_KEY))
        if outcome is Outcome.NO_PASSKEY:
            check_auth(spec, principal, signed=True, method=method, path=path)

    async def _check_lead(
        self, context: HubContext, scope: Scope, match: RouteMatch, principal: Principal, body: bytes
    ) -> Recheck | None:
        """An orchestrator's write on what another orchestrator leads is refused unless its agent has full access
        (`agent_hub.orchestration.gate`); the check the route's own transactions repeat."""
        route = (str(scope.get("method")), str(route_path(match.route)))
        holder = holder_of(principal, scope["headers"]) if route in GUARDED else None
        if holder is None:
            return None
        user, agent = cast(UUID, principal.principal_id), acting_agent(principal)
        return await asyncio.to_thread(check_lead, context, user, holder, route, match.path_params, body, agent)

    @staticmethod
    async def _tell_of_lead(context: HubContext, lead: Recheck | None) -> None:
        """After the write: the notices its transactions committed for the person whose agent with full access wrote
        on what another orchestrator leads (`gate.ACT`). Telling never changes the answer of the write."""
        if lead is None or not lead.told:
            return
        try:
            await publish_rows_async(context, await asyncio.to_thread(lead_told, context, lead.told))
        except Exception:
            LOG.error("lead: the notice of a write on a led target could not be published", exc_info=True)

    async def _http(self, scope: Scope, receive: Receive, send: Send) -> None:
        context: HubContext = self.hub.state.hub
        resolve_source(context, scope)
        match = scope[MATCH_KEY] = self.routes.match(scope)
        spec = match.spec or UNROUTED
        timing.route_found(route_path(match.route), route_kind(spec))
        if match.route is not None:
            scope[ROUTE_AUTH_KEY] = spec.auth
        write = match.route is not None and scope.get("method") in WRITE_METHODS
        try:
            signed = signed_headers(scope)
            self._precheck(context, scope, spec, signed)
            body = await read_body(scope, receive, spec.max_body)
            scope[BODY_KEY] = body
            principal = await self._authenticate(context, scope, spec, signed, body, path=route_path(match.route))
            scope[PRINCIPAL_KEY] = principal
            check_query(match.route, scope, context.config.features)
            if scope.get(STEP_GATED_KEY):
                await self._confirm_step(context, scope, spec, principal, body, path=str(route_path(match.route)))
            lead = await self._check_lead(context, scope, match, principal, body) if write else None
        except ClientGone:
            return
        except HubError as error:
            if write and error.code != "rate_limited" and isinstance(scope.get(PRINCIPAL_KEY), Principal):
                await self._settle(context, scope, match, Recording(), status=error.status, code=error.code)
            await self._send_error(context, scope, send, error)
            return
        request: Message = {"type": "http.request", "body": body, "more_body": False}
        acting = ACTING_AGENT.set(acting_agent(principal))
        try:
            if write:
                try:
                    with recording() as recorded, rechecked(lead):
                        await self._run(
                            context, scope, spec, prepend(request, receive), send, match=match, noted=recorded
                        )
                finally:
                    await self._tell_of_lead(context, lead)
            else:
                await self._run(context, scope, spec, prepend(request, receive), send, match=match)
        finally:
            ACTING_AGENT.reset(acting)

    async def _settle(
        self, context: HubContext, scope: Scope, match: RouteMatch, noted: Recording, *, status: int, code: str
    ) -> None:
        """Settle the audit of a write (module docstring step 8); a failure is logged, the answer still goes out."""
        principal: Principal = scope[PRINCIPAL_KEY]
        row = guard_row(
            principal,
            method=str(scope.get("method")),
            route=str(route_path(match.route)),
            status=status,
            code=code,
            path_params=match.path_params,
            query=single_query(scope),
            at=context.clock(),
        )
        try:
            query = query_key(scope.get("query_string", b""))
            with rechecked(None):  # the record of a refusal is no write on the target
                await asyncio.to_thread(settle, context.pool, context.read_log, noted, row, status=status, query=query)
        except Exception:
            LOG.error("audit: the write %s %s could not be settled", row.detail["method"], row.detail["route"])

    async def _send_error(self, context: HubContext, scope: Scope, send: Send, error: HubError) -> None:
        status = error.status
        head = scope.get("method") == "HEAD"
        body = error_bytes(error.code, error.detail)
        extra = [(name.lower().encode("ascii"), value.encode("ascii")) for name, value in error.headers.items()]
        signed = scope.get(SIGNED_KEY)
        if isinstance(signed, SignedHeaders):
            sent = b"" if head else body  # the signature covers the bytes that are sent
            extra += response_headers(context.signer, signed, status, sent, epoch_seconds(context.clock))
        for message in json_response_messages(status, body, extra, head=head):
            await send(message)

    async def _run(
        self,
        context: HubContext,
        scope: Scope,
        spec: RouteSpec,
        receive: Receive,
        send: Send,
        *,
        match: RouteMatch,
        noted: Recording | None = None,
    ) -> int:
        """Run the route. A response is held until its last chunk when it must be signed or, for a write (`noted` is
        its recorder), settled; a read with a `read_resource` is recorded before its first byte leaves."""
        status = 500
        started = False
        held: Message | None = None
        chunks: list[bytes] = []
        write = noted is not None
        head = scope.get("method") == "HEAD"

        async def release(start: Message) -> None:
            nonlocal started
            body = b"" if head else b"".join(chunks)
            headers = list(start.get("headers", []))
            signed = scope.get(SIGNED_KEY)
            if isinstance(signed, SignedHeaders):
                headers += response_headers(context.signer, signed, status, body, epoch_seconds(context.clock))
            if noted is not None:
                await self._settle(context, scope, match, noted, status=status, code=error_code(status, body))
            else:
                await self._admit_read(context, scope, spec, status)
            started = True
            await send({**start, "headers": headers})
            await send({"type": "http.response.body", "body": body})

        async def send_held(message: Message) -> None:
            nonlocal status, started, held
            if message["type"] == "http.response.start":
                status = int(message["status"])
                if write or (isinstance(scope.get(SIGNED_KEY), SignedHeaders) and not spec.streaming):
                    held = message
                    return
                if status >= 300 or not spec.streaming:
                    # an accepted stream records its own reads, so it can drop the stream when that fails (review M3)
                    await self._admit_read(context, scope, spec, status)
                started = True
            elif message["type"] == "http.response.body" and held is not None:
                chunks.append(message.get("body", b""))
                if message.get("more_body", False):
                    return
                start, held = held, None
                await release(start)
                return
            await send(message)
            if head and message["type"] == "http.response.start":
                await send({"type": "http.response.body", "body": b""})
                raise HeadAnswered

        try:
            await self.app(scope, receive, send_held)
        except Exception as exc:
            if not (head and started and contains(exc, HeadAnswered)):
                status = await self._failed(
                    context, scope, send, exc, status=status if started else None, match=match, noted=noted
                )
        finally:
            deferred = scope.get(DEFERRED_KEY)
            if isinstance(deferred, Deferred):
                deferred.settle()  # a read the route deferred that was not recorded so (`_admit_read`)
        return status

    async def _failed(
        self,
        context: HubContext,
        scope: Scope,
        send: Send,
        exc: Exception,
        *,
        status: int | None,
        match: RouteMatch,
        noted: Recording | None,
    ) -> int:
        """Log a failed route and answer `503 unavailable` unless its answer already started (`status` is then the
        status it started with); the status sent."""
        if isinstance(exc, ReadNotRecorded):
            LOG.error("request %s %s: the read could not be recorded", scope.get("method"), scope["path"])
        else:
            LOG.error("request %s %s: the route failed", scope.get("method"), scope["path"], exc_info=True)
        if status is not None:
            return status
        error = HubError(INTERNAL_ERROR)
        if noted is not None:
            await self._settle(context, scope, match, noted, status=error.status, code=error.code)
        await self._send_error(context, scope, send, error)
        return error.status

    async def _admit_read(self, context: HubContext, scope: Scope, spec: RouteSpec, status: int) -> None:
        """Record the read before its answer leaves the hub (`ReadNotRecorded` when that fails). A read its route
        deferred (`readlog.Deferred`) with an answer of one of its statuses commits its row without waiting for the
        disk and hands what only that row is (`readlog.Stored`) to the route's `Deferred`."""
        principal = scope.get(PRINCIPAL_KEY)
        if spec.read_resource is None or not isinstance(principal, Principal) or principal.kind == "anonymous":
            return
        deferred = scope.get(DEFERRED_KEY)
        lazy = isinstance(deferred, Deferred) and status in deferred.statuses
        try:
            row = read_row(
                principal,
                resource=spec.read_resource,
                status=status,
                path_params=scope.get("path_params", {}),
                query=single_query(scope),
                at=context.clock(),
                accepted=lazy and isinstance(deferred, Deferred) and status in deferred.accepted,
            )
            query = query_key(scope.get("query_string", b""), spec.read_cursor)
            if not lazy:
                if not context.read_log.repeated(row, query):
                    await asyncio.to_thread(context.read_log.admit, row, query)
                return
            recorded = context.read_log.repeated(row, query, lazy=True)
            if recorded is None:
                recorded = await asyncio.to_thread(context.read_log.admit, row, query, lazy=True)
        except Exception as exc:
            raise ReadNotRecorded from exc
        if isinstance(deferred, Deferred):
            deferred.recorded(recorded.row)

    async def _websocket(self, scope: Scope, receive: Receive, send: Send) -> None:
        context: HubContext = self.hub.state.hub
        resolve_source(context, scope)
        match = scope[MATCH_KEY] = self.routes.match(scope)
        spec = match.spec
        timing.route_found(route_path(match.route), "websocket")
        connect = await receive()
        try:
            if spec is None:
                raise HubError("not_found")
            signed = signed_headers(scope)
            self._precheck(context, scope, spec, signed)
            principal = await self._authenticate(context, scope, spec, signed, b"", path=route_path(match.route))
        except HubError:
            await send({"type": "websocket.close", "code": POLICY_VIOLATION})
            return
        scope[PRINCIPAL_KEY] = principal
        await self.app(scope, prepend(connect, receive), send)
