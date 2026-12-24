"""Routes of merge grants, merge requests and the merge freeze (ADR-1660; feature `merge_requests`):

- `GET /v1/workgroups/{wg}/merge-grants` (`wg:read`), `POST /v1/workgroups/{wg}/merge-grants` and
  `POST /v1/workgroups/{wg}/merge-grants/{grant}/revoke` (`org:member` and a live merge manager, never a session):
  `grants`.
- `GET /v1/workgroups/{wg}/merge-requests` (`wg:read`), `POST /v1/workgroups/{wg}/merge-requests` and
  `POST /v1/workgroups/{wg}/merge-requests/{request}/cancel` (`wg:write`, never a session; a session asks through its
  operation `github.merge`, `requests.for_task`, ADR-1905): `requests`.
- `GET /v1/workgroups/{wg}/pulls/{owner}/{name}/{number}/merge-conditions` (`wg:read`): every condition of the hub's
  merge of a pull request as a tree, `conditions`.
- `GET /v1/orgs/{org}/merge-freeze` (`org:member`) and `PUT /v1/orgs/{org}/merge-freeze` (`org:member` and a live
  merge manager, never a session): `freeze`.
- `GET /v1/orgs/{org}/merge-managers` (`org:member`), `POST /v1/orgs/{org}/merge-managers` and
  `POST /v1/orgs/{org}/merge-managers/{manager}/end` (`org:admin`, never a session): `managers` (owner decision of
  2026-12-18: a dedicated right to set grants and freeze merges).
- `GET /v1/orgs/{org}/pr-intents` (`org:member`, feature `hub_pr_orchestration`, ADR-1661): the read-only view of the
  intents the hub's pull request orchestration recorded and their runs (`agent_hub.prflow.view`). It is served here
  because `agent_hub/prflow/routes.py` is the release chain the planner imports, not a router.

An agent that acts as a session (`modes.choice.session_agent`) is refused `403 mode_needs_instruction` on every write,
so it never grants itself a right, freezes merges, asks for a release or cancels another request; it asks for the merge
of its own task's pull request through its operation `github.merge` (ADR-1905, `requests.for_task`). The user's hosted
orchestrator acts for its user (ADR-1528). Every route reads and writes the hub's own tables only.
"""

from __future__ import annotations

import asyncio
from typing import Any, cast
from uuid import UUID

from agent_hub.auth.keys import Principal
from agent_hub.crypto.encoding import parse_time
from agent_hub.errors import HubError
from agent_hub.features import HUB_PR_ORCHESTRATION, MERGE_REQUESTS
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.merging import conditions, freeze, grants, managers, requests
from agent_hub.merging.models import FreezeRequest, GrantRequest, ManagerRequest, MergeRequestBody
from agent_hub.modes.choice import session_agent
from agent_hub.prflow import view
from agent_hub.pulls.routes import NAME_RE, NUMBER_MAX, NUMBER_RE, OWNER_RE
from agent_hub.workgroups.routes import path_id

router = HubRouter()
GRANTS = "/v1/workgroups/{wg}/merge-grants"
REQUESTS = "/v1/workgroups/{wg}/merge-requests"
CONDITIONS = "/v1/workgroups/{wg}/pulls/{owner}/{name}/{number}/merge-conditions"
FREEZE = "/v1/orgs/{org}/merge-freeze"
MANAGERS = "/v1/orgs/{org}/merge-managers"
INTENTS = "/v1/orgs/{org}/pr-intents"


def _grants(context: HubContext, user: UUID, wg: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return grants.list_grants(connection, user, wg)


@router.get(GRANTS, auth="browser", right="wg:read", read_resource="workgroup.merge_grants", feature=MERGE_REQUESTS)
async def get_merge_grants(context: Context, principal: CurrentPrincipal, wg: str) -> dict[str, Any]:
    return await asyncio.to_thread(_grants, context, cast(UUID, principal.principal_id), path_id(wg))


def _create_grant(context: HubContext, principal: Principal, wg: UUID, body: GrantRequest) -> dict[str, Any]:
    with context.pool.connection() as connection, connection.transaction():
        return grants.create(
            connection,
            cast(UUID, principal.principal_id),
            wg,
            person=UUID(body.person_id),
            repo=body.repo,
            base=body.base,
            release=body.release,
            until=None if body.until is None else parse_time(body.until),
            now=context.clock(),
            session=session_agent(connection, principal),
        )


@router.post(GRANTS, auth="browser", right="org:member", feature=MERGE_REQUESTS)
async def post_merge_grant(
    context: Context, principal: CurrentPrincipal, wg: str, body: GrantRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(_create_grant, context, principal, path_id(wg), body)


def _revoke_grant(context: HubContext, principal: Principal, wg: UUID, grant: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection, connection.transaction():
        session = session_agent(connection, principal)
        return grants.revoke(
            connection, cast(UUID, principal.principal_id), wg, grant, now=context.clock(), session=session
        )


@router.post(GRANTS + "/{grant}/revoke", auth="browser", right="org:member", feature=MERGE_REQUESTS)
async def post_merge_grant_revoke(context: Context, principal: CurrentPrincipal, wg: str, grant: str) -> dict[str, Any]:
    return await asyncio.to_thread(_revoke_grant, context, principal, path_id(wg), path_id(grant))


def _requests(context: HubContext, user: UUID, wg: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return requests.list_requests(connection, user, wg)


@router.get(REQUESTS, auth="browser", right="wg:read", read_resource="workgroup.merge_requests", feature=MERGE_REQUESTS)
async def get_merge_requests(context: Context, principal: CurrentPrincipal, wg: str) -> dict[str, Any]:
    return await asyncio.to_thread(_requests, context, cast(UUID, principal.principal_id), path_id(wg))


def _create_request(context: HubContext, principal: Principal, wg: UUID, body: MergeRequestBody) -> dict[str, Any]:
    with context.pool.connection() as connection, connection.transaction():
        return requests.create(
            connection,
            cast(UUID, principal.principal_id),
            wg,
            repo=body.repo,
            number=body.number,
            base=body.base,
            head_sha=body.head_sha,
            key=body.idempotency_key,
            now=context.clock(),
            session=session_agent(connection, principal),
        )


@router.post(REQUESTS, auth="browser", right="wg:write", feature=MERGE_REQUESTS)
async def post_merge_request(
    context: Context, principal: CurrentPrincipal, wg: str, body: MergeRequestBody
) -> dict[str, Any]:
    return await asyncio.to_thread(_create_request, context, principal, path_id(wg), body)


def _cancel(context: HubContext, principal: Principal, wg: UUID, request: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection, connection.transaction():
        session = session_agent(connection, principal)
        return requests.cancel(
            connection, cast(UUID, principal.principal_id), wg, request, now=context.clock(), session=session
        )


@router.post(REQUESTS + "/{request}/cancel", auth="browser", right="wg:write", feature=MERGE_REQUESTS)
async def post_merge_request_cancel(
    context: Context, principal: CurrentPrincipal, wg: str, request: str
) -> dict[str, Any]:
    return await asyncio.to_thread(_cancel, context, principal, path_id(wg), path_id(request))


def _conditions(context: HubContext, user: UUID, wg: UUID, repo: str, number: int) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return conditions.read(connection, user, wg, (repo, number), context.clock())


@router.get(
    CONDITIONS, auth="browser", right="wg:read", read_resource="workgroup.merge_conditions", feature=MERGE_REQUESTS
)
async def get_merge_conditions(
    context: Context, principal: CurrentPrincipal, *, wg: str, owner: str, name: str, number: str
) -> dict[str, Any]:
    if not (OWNER_RE.fullmatch(owner) and NAME_RE.fullmatch(name) and NUMBER_RE.fullmatch(number)):
        raise HubError("not_found")
    if int(number) > NUMBER_MAX:
        raise HubError("not_found")
    user, repo = cast(UUID, principal.principal_id), f"{owner}/{name}".lower()
    return await asyncio.to_thread(_conditions, context, user, path_id(wg), repo, int(number))


def _freeze(context: HubContext, user: UUID, org: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return freeze.get(connection, user, org)


@router.get(FREEZE, auth="browser", right="org:member", read_resource="org.merge_freeze", feature=MERGE_REQUESTS)
async def get_merge_freeze(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    return await asyncio.to_thread(_freeze, context, cast(UUID, principal.principal_id), path_id(org))


def _put_freeze(context: HubContext, principal: Principal, org: UUID, body: FreezeRequest) -> dict[str, Any]:
    with context.pool.connection() as connection, connection.transaction():
        return freeze.put(
            connection,
            cast(UUID, principal.principal_id),
            org,
            frozen_=body.frozen,
            now=context.clock(),
            session=session_agent(connection, principal),
        )


@router.put(FREEZE, auth="browser", right="org:member", feature=MERGE_REQUESTS)
async def put_merge_freeze(
    context: Context, principal: CurrentPrincipal, org: str, body: FreezeRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(_put_freeze, context, principal, path_id(org), body)


def _managers(context: HubContext, user: UUID, org: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return managers.list_managers(connection, user, org)


@router.get(MANAGERS, auth="browser", right="org:member", read_resource="org.merge_managers", feature=MERGE_REQUESTS)
async def get_merge_managers(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    return await asyncio.to_thread(_managers, context, cast(UUID, principal.principal_id), path_id(org))


def _appoint(context: HubContext, principal: Principal, org: UUID, body: ManagerRequest) -> dict[str, Any]:
    with context.pool.connection() as connection, connection.transaction():
        return managers.appoint(
            connection,
            cast(UUID, principal.principal_id),
            org,
            person=UUID(body.person_id),
            now=context.clock(),
            session=session_agent(connection, principal),
        )


@router.post(MANAGERS, auth="browser", right="org:admin", feature=MERGE_REQUESTS)
async def post_merge_manager(
    context: Context, principal: CurrentPrincipal, org: str, body: ManagerRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(_appoint, context, principal, path_id(org), body)


def _end_manager(context: HubContext, principal: Principal, org: UUID, manager: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection, connection.transaction():
        session = session_agent(connection, principal)
        return managers.end(
            connection, cast(UUID, principal.principal_id), org, manager, now=context.clock(), session=session
        )


@router.post(MANAGERS + "/{manager}/end", auth="browser", right="org:admin", feature=MERGE_REQUESTS)
async def post_merge_manager_end(
    context: Context, principal: CurrentPrincipal, org: str, manager: str
) -> dict[str, Any]:
    return await asyncio.to_thread(_end_manager, context, principal, path_id(org), path_id(manager))


def _intents(context: HubContext, user: UUID, org: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return view.list_intents(connection, user, org)


@router.get(INTENTS, auth="browser", right="org:member", read_resource="org.pr_intents", feature=HUB_PR_ORCHESTRATION)
async def get_pr_intents(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    return await asyncio.to_thread(_intents, context, cast(UUID, principal.principal_id), path_id(org))
