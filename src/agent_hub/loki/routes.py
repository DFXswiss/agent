"""Routes of production logs (ADR-775; 03-api.md sections 4.5 and 6.1):

- `POST /v1/device/loki/query` (`device:session`): the runner asks the hub to run the query of one attempt of a
  `loki.query` operation of a session on the device. The hub admits it (`service.admit`, its own transaction), sends
  the one request to the log store with its own login (`client.fetch`, outside any transaction: one total deadline, the
  answer read as a capped stream), parses and shapes the answer in a worker thread (`client.read`, `answer.shape`,
  `run`) and records the outcome (`service.finish`, always once admitted: an unexpected failure is recorded as
  `upstream_error` before the request fails). The answer is `{outcome: "ok", result}` or `{outcome:
  "failed", code, message, retryable}`: the result exists only in this process's memory - nothing stores or logs it
  (the hub's request log names no body). A device that announced `loki.pending` gets `{outcome: "pending"}` as soon as
  the attempt is admitted and asks again with the same body: the query runs after the request (`pending`, ADR-1191
  section 4), so no request waits for the log store. An older runner does not know that answer: its request waits for
  the store as before. Before an answer of the store is relayed, the task's sessions are
  checked again (`_still_permitted`): a session whose resume or move outside the permitted model access the hub
  knows by then - reported by another device, which learns `logs_read` only with its next desired state - withholds
  the result (`rights_denied`); the attempt stays recorded `ok`, so `logs_read` stays set. A start whose report has not
  reached the hub yet is held by its claim (`claims`, ADR-775 section 3). For an accepted query that check runs in the
  request that hands the answer out.
- `POST /v1/device/loki/claim` (`device:session`): the device claims a start or resume of its session outside the
  permitted model access before it makes it (`claims`, LOKI-02); `{granted}`.
- `GET /v1/workgroups/{wg}/logs` (`wg:read`) and `PUT /v1/workgroups/{wg}/logs` (`org:admin`): the release and the
  record of the workgroup's log queries (`release`).

The store's refusals reach the session in plain words (E-05): `400` -> `params_invalid` with the store's message (a
LogQL parse error); `401` and `403` -> `upstream_error` naming the operator's remedy; `429` and `5xx` ->
`upstream_error`, retryable; no answer in time -> `timeout`, retryable; an answer larger than `client.MAX_BODY_BYTES`
-> `upstream_error` asking for a narrower query; anything else (a redirect, a body that is no query result or does
not decode) -> `upstream_error`. A message passes only as printable ASCII, bounded (`client.MAX_MESSAGE_BYTES` before
scrubbing, `MAX_MESSAGE` after), with the hub's user and password and the Access service token replaced by
`[hidden]`.
"""

from __future__ import annotations

import asyncio
import base64
from typing import Any, cast
from urllib.parse import urlsplit
from uuid import UUID

import httpx
from pydantic import BaseModel, ConfigDict, Field

from agent_hub.audit import recorder
from agent_hub.auth.fields import Uuid7
from agent_hub.config import LokiLogin
from agent_hub.device import features
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.events import totals
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.loki import answer, claims, client, pending, release, service
from agent_hub.loki.service import Admission, Refused
from agent_hub.orgs import rights
from agent_hub.workgroups.routes import path_id

router = HubRouter()
MAX_MESSAGE = 600
HIDDEN = "[hidden]"
PENDING = {"outcome": "pending"}
"""The query is admitted and runs; the device asks again with the same body."""
BUSY = "The log store is not available right now; try again later."
SLOW = "The log store did not answer in time; try again later."
BROKEN = "The log store answered with something that is no query result."
LOGIN = "The log store refused the platform's login; an operator renews it. Nothing was read."
PATH = "The log store does not admit the platform's login to the query path; an operator fixes it."
TOO_LARGE = (
    "The answer of the log store is larger than the platform reads at once; narrow the selector, shorten the time"
    " range, lower the limit or use a larger step."
)


class QueryRequest(BaseModel):
    """Body of `POST /v1/device/loki/query`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    operation_id: Uuid7
    session_id: Uuid7
    attempt: int = Field(ge=1, le=4)
    params: dict[str, Any]


class ClaimRequest(BaseModel):
    """Body of `POST /v1/device/loki/claim`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    session_id: Uuid7
    position: int = Field(ge=0, le=9007199254740991)


class ReleaseRequest(BaseModel):
    """Body of `PUT /v1/workgroups/{wg}/logs`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    enabled: bool


def _hidden(login: LokiLogin) -> list[str]:
    """What a message must not show (ADR-775 sections 1 and 2): the store's address (base URL and host), the Basic
    token of the login and its password and user, and the Access service token's id and secret when the login has
    one, longest first."""
    token = base64.b64encode(f"{login.user}:{login.password}".encode()).decode()
    host = urlsplit(login.url).hostname or ""
    found = {login.url.rstrip("/"), host, token, login.password, login.user} - {""}
    if login.access is not None:
        found |= {login.access.client_id, login.access.client_secret}
    return sorted(found, key=len, reverse=True)


def plain(text: str | None, login: LokiLogin) -> str:
    """A message of the store for the session: no address or secret of the login (`_hidden`), printable ASCII,
    bounded. A secret the 4096-byte bound of `client._message` cut in two lies far beyond the `MAX_MESSAGE`
    characters kept here."""
    found = text or ""
    for secret in _hidden(login):
        found = found.replace(secret, HIDDEN)
    found = "".join(char if " " <= char <= "~" else " " for char in found).strip()
    return found[:MAX_MESSAGE]


def failed(code: str, message: str, *, retryable: bool = False) -> dict[str, Any]:
    return {"outcome": "failed", "code": code, "message": message, "retryable": retryable}


def _refused_query(said: str) -> str:
    return f"The log store refused the query: {said.rstrip('.')}." if said else "The log store refused the query."


def refusal(refused: client.Refused, login: LokiLogin) -> tuple[str, dict[str, Any]]:
    """The recorded outcome and the answer of a refusal of the store (module docstring)."""
    if refused.status == 429 or refused.status >= 500:
        return "upstream_error", failed("upstream_error", BUSY, retryable=True)
    if refused.status == 400:
        return "params_invalid", failed("params_invalid", _refused_query(plain(refused.message, login)))
    texts = {401: LOGIN, 403: PATH}
    return "upstream_error", failed("upstream_error", texts.get(refused.status, BROKEN))


def _shaped(status: int, body: bytes, admission: Admission) -> dict[str, Any]:
    """The result of a fetched answer (`client.read`, `answer.shape`): CPU work, run in a worker thread."""
    return answer.shape(client.read(status, body), admission.query)


async def run(login: LokiLogin, admission: Admission) -> tuple[str, int, dict[str, Any]]:
    """`(outcome, entries, answer)` of one admitted query at the store: the network on the event loop, the parsing and
    shaping of the answer in a worker thread."""
    try:
        status, body = await client.fetch(login, admission.query.request())
        result = await asyncio.to_thread(_shaped, status, body, admission)
    except client.Refused as refused:
        outcome, found = refusal(refused, login)
    except (TimeoutError, httpx.TimeoutException):
        outcome, found = "timeout", failed("timeout", SLOW, retryable=True)
    except httpx.TransportError:
        outcome, found = "upstream_error", failed("upstream_error", BUSY, retryable=True)
    except client.TooLarge:
        outcome, found = "upstream_error", failed("upstream_error", TOO_LARGE)
    except (answer.Broken, httpx.HTTPError):
        # any other failure of the exchange, for example a body that does not decode (`httpx.DecodingError`)
        outcome, found = "upstream_error", failed("upstream_error", BROKEN)
    else:
        return "ok", int(result["rows_total"]), {"outcome": "ok", "result": result}
    return outcome, 0, found


def _admit(context: HubContext, device: UUID, request: service.Request) -> tuple[Admission | dict[str, Any], bool]:
    """The admission or its refusal, and whether the device asks again for the answer (`features.LOKI_PENDING`)."""
    with context.pool.connection() as connection, connection.transaction():
        asks_again = features.announced(connection, device, features.LOKI_PENDING)
        try:
            admission = service.admit(
                connection, device, request, context.clock(), configured=context.config.loki is not None
            )
        except Refused as refused:
            return failed(refused.code, refused.message, retryable=refused.retryable), asks_again
        return admission, asks_again


def _still_permitted(context: HubContext, task_id: UUID) -> bool:
    """The hub knows of no session of the task that is resuming, outside the permitted access, on no known access or
    with an open claim (`service.outside_permitted`, ADR-775 section 3 as amended on 2026-12-23)."""
    with context.pool.connection() as connection:
        return not service.outside_permitted(connection, task_id)


def _finish(context: HubContext, admission: Admission, outcome: str, entries: int) -> None:
    with context.pool.connection() as connection, connection.transaction():
        service.finish(connection, admission, outcome, entries, context.clock())


async def _attempt(context: HubContext, admission: Admission) -> dict[str, Any]:
    """The answer of an admitted query, its outcome recorded. An admitted attempt is always finished: also a failure in
    `run` closes its row and writes the second audit row."""
    outcome, entries = "upstream_error", 0
    try:
        outcome, entries, found = await run(cast(LokiLogin, context.config.loki), admission)
    finally:
        await asyncio.to_thread(_finish, context, admission, outcome, entries)
    return found


async def _relayed(context: HubContext, task_id: UUID, found: dict[str, Any]) -> dict[str, Any]:
    """The answer for the device; a result only while the task's sessions are still permitted (module docstring). The
    attempt stays recorded `ok`: the store answered the hub."""
    if found["outcome"] == "ok" and not await asyncio.to_thread(_still_permitted, context, task_id):
        return failed("rights_denied", service.NOT_PERMITTED)
    return found


@router.post("/v1/device/loki/query", auth="device", right="device:session")
async def post_query(context: Context, principal: ActiveDevice, body: QueryRequest) -> dict[str, Any]:
    device = device_id(principal)
    request = service.Request(UUID(body.operation_id), UUID(body.session_id), body.attempt, body.params)
    key = pending.Key(device, request.operation_id, request.session_id, request.attempt)
    accepted = pending.find(key)
    if accepted is not None:
        # it changes nothing: the admission audited the attempt, the running query audits its outcome (`service.finish`)
        recorder.deferred()
        if not accepted.query.done():
            return PENDING
        return await _relayed(context, accepted.task_id, pending.take(key))
    admitted, asks_again = await asyncio.to_thread(_admit, context, device, request)
    if isinstance(admitted, dict):
        return admitted
    if asks_again:
        pending.accept(key, admitted.operation.task_id, _attempt(context, admitted))
        return PENDING
    return await _relayed(context, admitted.operation.task_id, await _attempt(context, admitted))


def _claim(context: HubContext, device: UUID, session_id: UUID, position: int) -> dict[str, Any]:
    with context.pool.connection() as connection, connection.transaction():
        return {"granted": claims.claim(connection, device, session_id, position, context.clock())}


@router.post("/v1/device/loki/claim", auth="device", right="device:session")
async def post_claim(context: Context, principal: ActiveDevice, body: ClaimRequest) -> dict[str, Any]:
    """A device claims a start or resume of its session outside the permitted model access (`claims`, LOKI-02)."""
    return await asyncio.to_thread(_claim, context, device_id(principal), UUID(body.session_id), body.position)


def _view(context: HubContext, user: UUID, wg: UUID, before: str | None, limit: str | None) -> dict[str, Any]:
    page = release.window(before, totals.bounded_limit(limit))
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.WG_READ, wg_id=wg)
        return release.view(connection, wg, configured=context.config.loki is not None, page=page)


def _set(context: HubContext, user: UUID, wg: UUID, enabled: bool) -> dict[str, Any]:
    with context.pool.connection() as connection, connection.transaction():
        return release.set_release(connection, user, wg, enabled, context.clock())


@router.get("/v1/workgroups/{wg}/logs", auth="browser", right="wg:read", read_resource="workgroup.logs")
async def get_logs(
    context: Context, principal: CurrentPrincipal, wg: str, before: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_view, context, user, path_id(wg), before, limit)


@router.put("/v1/workgroups/{wg}/logs", auth="browser", right="org:admin")
async def put_logs(context: Context, principal: CurrentPrincipal, wg: str, body: ReleaseRequest) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_set, context, user, path_id(wg), body.enabled)
