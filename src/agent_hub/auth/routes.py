"""Routes of the authentication area (03-api.md section 4.1): passkey registration and login, session end, recovery
(`agent_hub.auth.recovery`), the removal of a passkey (`agent_hub.auth.passkeys_manage`), the withdrawal of an
unfinished registration (`agent_hub.auth.jobs.abandon_registration`, KOR-22) and the approval passkeys of deploy
approvals (`agent_hub.auth.approval_passkeys`, 03-api.md section 4.1b, ADR-849 section 5).

The handlers run their database work in a worker thread; refusals leave as `{"error": "<code>"}`.
"""

from __future__ import annotations

import asyncio
from typing import Any

from starlette.requests import Request

from agent_hub.auth import approval_passkeys, jobs, login, passkeys_manage, recovery, register, sessions
from agent_hub.auth.fields import Empty
from agent_hub.events.routes import parse_count
from agent_hub.http.context import Context, CurrentPrincipal
from agent_hub.http.pipeline import limit_source
from agent_hub.http.routing import HubRouter

router = HubRouter()


@router.post("/v1/passkeys/register/begin", auth="anon_or_browser", right=("anon", "user"))
async def register_begin(body: register.RegisterBegin, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    return await asyncio.to_thread(register.begin, context, body, principal)


@router.post("/v1/passkeys/register/finish", auth="anon_or_browser", right=("anon", "user"))
async def register_finish(
    body: register.RegisterFinish, context: Context, principal: CurrentPrincipal
) -> dict[str, Any]:
    return await asyncio.to_thread(register.finish, context, body, principal)


@router.get("/v1/me/approval-passkeys", auth="browser", right="user", read_resource="me.approval_passkeys")
async def approval_passkeys_list(
    context: Context,
    principal: CurrentPrincipal,
    *,
    limit: str | None = None,
    after: str | None = None,
    first: str | None = None,
    agent_keys: str | None = None,
    agent_acts: str | None = None,
) -> dict[str, Any]:
    size = parse_count(limit, approval_passkeys.PAGE_MAX, 1, approval_passkeys.PAGE_MAX)
    start = None if after is None else approval_passkeys.decode_cursor(after)
    front = None if first is None else approval_passkeys.decode_first(first)
    asked = approval_passkeys.decode_agent_keys(agent_keys)
    acts = approval_passkeys.decode_agent_acts(agent_acts)
    return await asyncio.to_thread(
        approval_passkeys.listing,
        context,
        principal,
        limit=size,
        after=start,
        first=front,
        agent_keys=asked,
        agent_acts=acts,
    )


@router.post("/v1/me/approval-passkeys/register/begin", auth="browser", right="user")
async def approval_passkeys_begin(
    body: approval_passkeys.ApprovalBegin, context: Context, principal: CurrentPrincipal
) -> dict[str, Any]:
    return await asyncio.to_thread(approval_passkeys.begin, context, principal, body)


@router.post("/v1/me/approval-passkeys/register/finish", auth="browser", right="user")
async def approval_passkeys_finish(
    body: approval_passkeys.ApprovalFinish, context: Context, principal: CurrentPrincipal
) -> dict[str, Any]:
    return await asyncio.to_thread(approval_passkeys.finish, context, principal, body)


@router.delete("/v1/me/approval-passkeys/{credential_id}", auth="browser", right="user")
async def approval_passkeys_retire(credential_id: str, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    return await asyncio.to_thread(approval_passkeys.retire, context, principal, credential_id)


@router.post("/v1/passkeys/login/begin", auth="anon", right="anon")
async def login_begin(body: login.LoginBegin, context: Context) -> dict[str, Any]:
    return await asyncio.to_thread(login.begin, context, body)


@router.post("/v1/passkeys/login/finish", auth="anon", right="anon")
async def login_finish(body: login.LoginFinish, context: Context) -> dict[str, Any]:
    return await asyncio.to_thread(login.finish, context, body)


@router.post("/v1/session/end", auth="browser", right="user")
async def session_end(_body: Empty, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    return await asyncio.to_thread(sessions.end_session, context, principal)


@router.post("/v1/session/renew", auth="browser", right="user")
async def session_renew(_body: Empty, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    return await asyncio.to_thread(sessions.renew_session, context, principal)


def recovery_limit(request: Request) -> recovery.SourceLimit:
    """The per-source limit of `recovery/begin` of this hub process (kept in the app state)."""
    state = request.app.state
    limit: recovery.SourceLimit | None = getattr(state, "recovery_limit", None)
    if limit is None:
        limit = state.recovery_limit = recovery.SourceLimit()
    return limit


@router.post("/v1/recovery/begin", auth="anon", right="anon")
async def recovery_begin(body: recovery.RecoveryBegin, context: Context, request: Request) -> dict[str, Any]:
    source = limit_source(request.scope)
    return await asyncio.to_thread(recovery.begin, context, body, source, recovery_limit(request))


@router.post("/v1/recovery/finish", auth="anon", right="anon")
async def recovery_finish(body: recovery.RecoveryFinish, context: Context) -> dict[str, Any]:
    return await asyncio.to_thread(recovery.finish, context, body)


@router.delete("/v1/passkeys/{credential_id}", auth="browser", right="user")
async def remove_passkey(credential_id: str, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    return await asyncio.to_thread(passkeys_manage.remove, context, principal, credential_id)


@router.delete("/v1/me/registration", auth="browser", right="user")
async def abandon_registration(context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    return await asyncio.to_thread(jobs.abandon_registration, context, principal.principal_id)
