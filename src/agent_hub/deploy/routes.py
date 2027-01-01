"""Routes of deploy targets and their sealed mailbox (ADR-849 sections 3.5, 3.6 and 4; 03-api.md section 4.21).

| Route | Caller |
|---|---|
| `POST /v1/workgroups/{wg}/deploy-targets` | a member who writes the workgroup (`targets.create`) |
| `GET /v1/workgroups/{wg}/deploy-targets?before=&limit=&total=&people=` | a member who reads the workgroup: one page |
| `GET /v1/deploy-targets/{id}` | a member who reads the target's workgroup |
| `PUT /v1/deploy-targets/{id}/ask` | a member who writes the workgroup: the people to ask (`targets.set_ask`) |
| `POST /v1/deploy-targets/{id}/retire` | a member who writes the workgroup (`targets.retire`) |
| `POST /v1/deploy-targets/{id}/take-over` | a member who writes the workgroup (`targets.take_over`, ADR-5312) |
| `GET /v1/deploy-targets/{id}/entries?after=&before=&limit=` | the device (section 3.6) or a reader of the workgroup |
| `POST /v1/deploy-targets/{id}/proposals` | the device |
| `PUT /v1/deploy-targets/{id}/status` | the device |
| `POST /v1/deploy-targets/{id}/signatures` | a member who reads the workgroup |
| `GET /v1/orgs/{org}/deploy-attention?before=&limit=` | a member of the org: the caller's open deploy requests |

A stored proposal or status, a change of the people to ask and a retirement derive the target's attention records in
their transaction and publish the `deploy.attention` rows they wrote after the commit (`agent_hub.deploy.attention`,
ADR-849 section 7).

The device's routes take no browser session: `POST .../proposals` and `PUT .../status` are of the authentication class
`anon` and authenticate the device by its `X-Deploy-*` headers alone (`entries.authenticate`); `GET .../entries` is
`anon_or_browser`, so an unsigned request is the device's and a signed one a member's (a browser session or an agent
of the member). A new entry answers `201 {"seq"}`, its idempotent repeat `200 {"seq"}`.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from agent_hub.agents import production
from agent_hub.attention.read import readable_workgroups
from agent_hub.credentials.routes import user_author
from agent_hub.db import snapshot
from agent_hub.deploy import attention, entries, targets
from agent_hub.deploy.targets import NewTarget, Target
from agent_hub.device.tasks import decode_cursor, encode_cursor
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.notifications import rules
from agent_hub.orgs import rights
from agent_hub.orgs.routes import parse_id, user_id

router = HubRouter()
UUID7 = r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
Uuid = Annotated[str, Field(pattern=UUID7)]
MAX_SAFE_INTEGER = 2**53 - 1
ENTRY_BYTES = 65536
"""A request body of the device API (ADR-849 section 3.4, `size_exceeded` 413)."""
_DECIMAL_RE = re.compile(r"0|[1-9][0-9]{0,15}")
ATTENTION_DEFAULT = 50
ATTENTION_MAX = 100
"""The page of `GET /v1/orgs/{org}/deploy-attention` (as the attention lists of ADR-076 section 4)."""


class CreateBody(BaseModel):
    """Body of `POST /v1/workgroups/{wg}/deploy-targets` (the record form is checked by `targets.create`)."""

    model_config = ConfigDict(extra="forbid")
    record: dict[str, Any]
    device_sig: str = Field(max_length=256)
    device_kem: str = Field(max_length=64)
    reader_kem: str = Field(max_length=64)
    ask: list[Uuid] = Field(max_length=targets.MAX_ASK)


class AskBody(BaseModel):
    """Body of `PUT /v1/deploy-targets/{id}/ask`."""

    model_config = ConfigDict(extra="forbid")
    ask: list[Uuid] = Field(max_length=targets.MAX_ASK)
    expected_version: int = Field(strict=True, ge=1, le=MAX_SAFE_INTEGER)


class EmptyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


async def _in_transaction[T](context: HubContext, work: Callable[[Any], T]) -> T:
    def run() -> T:
        with context.pool.connection() as connection, connection.transaction():
            return work(connection)

    return await asyncio.to_thread(run)


def _path(text: str, *, write: bool = False) -> UUID:
    found = parse_id(text)
    if found is None:
        raise HubError("forbidden" if write else "not_found")
    return found


def _count(text: str | None, default: int, minimum: int, maximum: int) -> int:
    """A decimal query parameter within its bounds (`400 request_invalid` otherwise)."""
    if text is None:
        return default
    if _DECIMAL_RE.fullmatch(text) is None or not minimum <= int(text) <= maximum:
        raise HubError("request_invalid")
    return int(text)


def _member(principal: CurrentPrincipal) -> bool:
    """A signed request of a member (a browser session or an agent), not the device's unsigned one."""
    return principal.kind in ("session", "agent")


def _request_target(request: Request) -> str:
    """The request target exactly as received: the raw path and, when sent, the raw query string."""
    raw = request.scope.get("raw_path") or request.scope["path"].encode("ascii")
    query = request.scope.get("query_string", b"")
    text = bytes(raw).decode("latin-1")
    return text + "?" + bytes(query).decode("latin-1") if query else text


async def _device(context: HubContext, request: Request, target: str) -> Target:
    """The device authentication of ADR-849 section 3.6 over the request as received."""
    body = await request.body()
    device = entries.DeviceRequest(
        method=request.method,
        request_target=_request_target(request),
        headers={name: request.headers[name] for name in entries.DEVICE_HEADERS if name in request.headers},
        body=body,
    )
    return await asyncio.to_thread(entries.authenticate, context, target, device)


def _seq(appended: entries.Appended) -> JSONResponse:
    return JSONResponse({"seq": appended.seq}, status_code=201 if appended.created else 200)


def _taking(
    connection: Any, principal: CurrentPrincipal, act: str, now: datetime, told: list[Any]
) -> Callable[[UUID], production.Bound | None]:
    """What a step of a deploy target asks once it holds its own lock: the agent with full access that takes the step
    `act` on the target, None for a browser session (`agents.production.taken`, ADR-5312). The notification of the
    person goes to `told`, which the route publishes after its commit."""

    def made_by(target: UUID) -> production.Bound | None:
        bound, notices = production.taken(connection, principal, act, target, now)
        told.extend(notices)
        return bound

    return made_by


# --- deploy targets (ADR-849 section 4) ---


@router.post("/v1/workgroups/{wg}/deploy-targets", auth="browser", right="wg:write")
async def create_target(wg: str, body: CreateBody, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    wg_id, user = _path(wg, write=True), user_id(principal)
    new = NewTarget(
        record=body.record,
        device_sig=body.device_sig,
        device_kem=body.device_kem,
        reader_kem=body.reader_kem,
        ask=[UUID(item) for item in body.ask],
    )

    def work(connection: Any) -> tuple[UUID, list[Any]]:
        author, now = user_author(connection, principal), context.clock()
        told: list[Any] = []
        made_by = _taking(connection, principal, production.TARGET_ADD, now, told)
        created = targets.create(connection, wg=wg_id, new=new, author=author, user=user, now=now, made_by=made_by)
        return created, told

    created, notified = await _in_transaction(context, work)
    await rules.publish_rows_async(context, notified)
    return {"id": str(created)}


@router.get(
    "/v1/workgroups/{wg}/deploy-targets", auth="browser", right="wg:read", read_resource="workgroup.deploy_targets"
)
async def list_targets(
    wg: str,
    context: Context,
    principal: CurrentPrincipal,
    *,
    before: str | None = None,
    limit: str | None = None,
    total: str | None = None,
    people: str | None = None,
) -> dict[str, Any]:
    wg_id, user = _path(wg), user_id(principal)
    count = _count(limit, targets.PAGE_DEFAULT, 1, targets.PAGE_MAX)
    asked = None if people is None else _count(people, targets.MAX_ASK, 1, targets.MAX_ASK)
    cursor = None if before is None else parse_id(before)
    if before is not None and cursor is None:
        raise HubError("request_invalid")
    if total not in (None, "true"):
        raise HubError("request_invalid", detail={"pointers": ["/total"]})

    def work(connection: Any) -> dict[str, Any]:
        found, more = targets.listing(connection, user=user, wg=wg_id, before=cursor, limit=count)
        answer: dict[str, Any] = {"targets": [targets.view(target, people=asked) for target in found], "more": more}
        if total is not None and cursor is None:  # the first page names it, the count only when more follow
            answer["total"] = targets.total(connection, wg_id) if more else len(found)
        return answer

    return await asyncio.to_thread(snapshot.read, context.pool, work)  # the page and its total see the same targets


@router.get("/v1/deploy-targets/{id}", auth="browser", right="wg:read", read_resource="deploy_target")
async def get_target(id: str, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    target_id, user = _path(id), user_id(principal)
    found = await _in_transaction(context, lambda c: targets.readable(c, user, target_id))
    return {"target": targets.view(found)}


@router.put("/v1/deploy-targets/{id}/ask", auth="browser", right="wg:write")
async def put_ask(id: str, body: AskBody, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    target_id, user = _path(id, write=True), user_id(principal)

    def work(connection: Any) -> tuple[int, list[Any]]:
        now = context.clock()
        version = targets.set_ask(
            connection,
            target_id=target_id,
            ask=[UUID(item) for item in body.ask],
            expected_version=body.expected_version,
            author=user_author(connection, principal),
            user=user,
            now=now,
        )
        # a person no longer asked leaves the open request's attention, a new one enters it (ADR-849 section 7)
        return version, attention.refresh(connection, target_id, now)

    version, notified = await _in_transaction(context, work)
    await rules.publish_rows_async(context, notified)
    return {"version": version}


@router.post("/v1/deploy-targets/{id}/retire", auth="browser", right="wg:write")
async def retire_target(id: str, body: EmptyBody, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    target_id, user = _path(id, write=True), user_id(principal)

    def work(connection: Any) -> None:
        author = user_author(connection, principal)
        now = context.clock()
        targets.retire(connection, target_id=target_id, author=author, user=user, now=now)
        # its people leave the attention of its open request (ADR-849 sections 4 and 7); a retired target tells nobody
        attention.refresh(connection, target_id, now)

    await _in_transaction(context, work)
    return {}


@router.post("/v1/deploy-targets/{id}/take-over", auth="browser", right="wg:write")
async def take_over_target(id: str, body: EmptyBody, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    target_id, user = _path(id, write=True), user_id(principal)

    def work(connection: Any) -> tuple[bool, list[Any]]:
        author, now = user_author(connection, principal), context.clock()
        told: list[Any] = []
        made_by = _taking(connection, principal, production.TARGET_TAKE, now, told)
        taken = targets.take_over(connection, target_id=target_id, author=author, user=user, now=now, made_by=made_by)
        return taken, told

    taken, notified = await _in_transaction(context, work)
    await rules.publish_rows_async(context, notified)
    return {"taken_over": taken}


# --- the attention of open requests (ADR-849 section 7) ---


@router.get(
    "/v1/orgs/{org}/deploy-attention",
    auth="browser",
    right="org:member",
    read_resource="org.deploy_attention",
)
async def list_deploy_attention(
    org: str, context: Context, principal: CurrentPrincipal, before: str | None = None, limit: str | None = None
) -> dict[str, Any]:
    org_id, user = _path(org), user_id(principal)
    count = _count(limit, ATTENTION_DEFAULT, 1, ATTENTION_MAX)
    cursor = None if before is None else decode_cursor(before)

    def work(connection: Any) -> tuple[list[dict[str, Any]], Any, int]:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org_id)
        wgs = readable_workgroups(connection, org_id, user)
        return attention.list_mine(
            connection, org=org_id, user=user, wgs=wgs, now=context.clock(), before=cursor, limit=count
        )

    items, following, total = await _in_transaction(context, work)
    return {
        "items": items,
        "next_before": None if following is None else encode_cursor(*following),
        "total": total,
    }


# --- the mailbox (ADR-849 sections 3.5 and 3.6) ---


@router.get(
    "/v1/deploy-targets/{id}/entries",
    auth="anon_or_browser",
    right=("anon", "wg:read"),
    read_resource="deploy_target.entries",
)
async def get_entries(
    id: str,
    request: Request,
    *,
    context: Context,
    principal: CurrentPrincipal,
    after: str | None = None,
    before: str | None = None,
    limit: str | None = None,
) -> Response:
    if _member(principal):
        target_id, user = _path(id), user_id(principal)
        target = await _in_transaction(context, lambda c: targets.readable(c, user, target_id))
    else:
        target = await _device(context, request, id)
    newest = before is not None
    if newest and after is not None:  # one direction per read
        raise HubError("request_invalid")
    start = _count(before if newest else after, 0, 0, MAX_SAFE_INTEGER)
    count = _count(limit, entries.PAGE_DEFAULT, 1, entries.PAGE_MAX)
    entries.read_limit(context, target)
    page = await asyncio.to_thread(entries.page, context, target, start=start, limit=count, newest=newest)
    return Response(content=page, media_type="application/json")


async def _device_entry(context: HubContext, request: Request, id: str, kind: str) -> JSONResponse:
    target = await _device(context, request, id)
    entry = entries.parse_entry(await request.body())
    appended = await asyncio.to_thread(
        entries.append, context, target_id=target.id, kind=kind, entry=entry, by_user=None
    )
    await rules.publish_rows_async(context, appended.notified)
    return _seq(appended)


@router.post("/v1/deploy-targets/{id}/proposals", auth="anon", right="anon", max_body=ENTRY_BYTES)
async def post_proposal(id: str, request: Request, context: Context) -> JSONResponse:
    return await _device_entry(context, request, id, "proposal")


@router.put("/v1/deploy-targets/{id}/status", auth="anon", right="anon", max_body=ENTRY_BYTES)
async def put_status(id: str, request: Request, context: Context) -> JSONResponse:
    return await _device_entry(context, request, id, "status")


@router.post("/v1/deploy-targets/{id}/signatures", auth="browser", right="wg:read", max_body=ENTRY_BYTES)
async def post_signature(id: str, request: Request, context: Context, principal: CurrentPrincipal) -> JSONResponse:
    target_id, user = _path(id, write=True), user_id(principal)
    entry = entries.parse_entry(await request.body())

    def reader(connection: Any, target: Target) -> None:
        rights.require(connection, user, rights.WG_READ, wg_id=target.wg_id)

    def signer(connection: Any, target: Target, now: datetime) -> tuple[production.Bound | None, list[Any]]:
        # the agent with full access that stores the entry, asked under the target's lock (ADR-5312 section 6)
        return production.taken(connection, principal, production.SIGN, target.id, now)

    appended = await asyncio.to_thread(
        entries.append,
        context,
        target_id=target_id,
        kind="signature",
        entry=entry,
        by_user=user,
        user_check=reader,
        signer=signer,
    )
    await rules.publish_rows_async(context, appended.notified)
    return _seq(appended)
