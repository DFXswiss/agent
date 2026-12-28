"""Routes of the acts of a person on GitHub (ADR-3726):

- `GET /v1/orgs/{org}/person-acts?repo=&number=` (`org:member`): `store.of_page`, what the caller may do on the pull
  request with their own account, what each act passes over, and the newest acts.
- `POST /v1/orgs/{org}/person-acts` (`org:member`): `store.create`. The person's browser sends the request it sealed;
  the person's local agent and the hosted orchestrator only ask for the act (`agents.scope.ORCHESTRATOR_EXCEPTIONS`):
  the person confirms exactly it, and the request comes from that confirmation (`stepconfirm.gate.envelope_of`). An
  agent without one is refused `403 forbidden` `human_only`, a session always.
- `POST /v1/orgs/{org}/person-pulls` (`org:member`): `outside.name`, a pull request of a repository the hub does not
  keep, which the hub then reads in the background; it answers the page of `GET`.
- `PUT /v1/me/github-account` (`user`): `rights.name`, the account of the caller's own sealed record, which the browser
  and the person's agents open.
- `POST /v1/device/requests/{id}/person-act` (`device_addressed`): `store.ask`, by a central executor before its write.

A release of DFXswiss/agent is approved with `POST /v1/workgroups/{wg}/release-approvals` instead (`release`). No route
waits for GitHub: each reads and writes the hub's own tables only (ADR-1191).
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import Query, Request

from agent_hub.audit.recorder import unchanged
from agent_hub.auth.keys import Principal
from agent_hub.db import snapshot
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.modes.choice import session_agent
from agent_hub.orgs import rights as org_rights
from agent_hub.personacts import outside, rights, store
from agent_hub.personacts.models import COMMON, AccountBody, AskBody, PersonActBody, PullBody
from agent_hub.requests import store as device_requests
from agent_hub.stepconfirm import gate
from agent_hub.stream.publish import hint
from agent_hub.workflowruns.routes import switches
from agent_hub.workgroups.routes import path_id

router = HubRouter()
ACTS = "/v1/orgs/{org}/person-acts"
PULLS = "/v1/orgs/{org}/person-pulls"
ACCOUNT = "/v1/me/github-account"
ASK = "/v1/device/requests/{id}/person-act"
Repo = Annotated[str, Query(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")]
Number = Annotated[int, Query(ge=1, le=2_147_483_647)]


def _scope(context: HubContext, user: UUID, org: UUID) -> store.Scope:
    return store.Scope(user, org, context.clock(), switches(context.config.features))


def _page(context: HubContext, user: UUID, org: UUID, repo: str, number: int) -> dict[str, Any]:
    scope = _scope(context, user, org)
    return snapshot.read(context.pool, lambda connection: store.of_page(connection, scope, repo.lower(), number))


@router.get(ACTS, auth="browser", right="org:member", read_resource="org.person_acts")
async def get_person_acts(
    context: Context, principal: CurrentPrincipal, org: str, repo: Repo, number: Number
) -> dict[str, Any]:
    return await asyncio.to_thread(_page, context, cast(UUID, principal.principal_id), path_id(org), repo, number)


def _sealed(connection: Any, principal: Principal, body: PersonActBody, target: str, raw: bytes) -> dict[str, Any]:
    """The request the person's own identity signed: the browser's own, or that of the confirmation an agent used."""
    if principal.kind != "agent":
        if body.request is None:
            raise HubError("request_invalid", detail={"pointers": ["/request"]})
        return body.request
    if session_agent(connection, principal):
        raise HubError("mode_needs_instruction")
    agent = cast(UUID, principal.attributes["agent_id"])
    found = gate.envelope_of(connection, cast(UUID, principal.principal_id), agent, target, raw)
    if found is None:
        raise HubError("forbidden", detail={"reason": "human_only"})
    return found


def _create(
    context: HubContext, principal: Principal, org: UUID, body: PersonActBody, target: str, raw: bytes
) -> dict[str, Any]:
    fields = body.model_dump(exclude=set(COMMON) - {"act"})
    asked = store.Asked(**{**fields, "repo": body.repo.lower()})
    with context.pool.connection() as connection, connection.transaction():
        org_rights.require(connection, cast(UUID, principal.principal_id), org_rights.ORG_MEMBER, org_id=org)
        envelope = _sealed(connection, principal, body, target, raw)
        made, request = store.create(
            connection,
            _scope(context, cast(UUID, principal.principal_id), org),
            asked,
            body.passed_over,
            envelope,
            root_key=context.config.platform_root_key,
        )
    hint(request.device_id, "request", {"request_id": str(request.id)})  # after the commit
    return {"act": made}


@router.post(ACTS, auth="browser", right="org:member")
async def post_person_act(
    context: Context, principal: CurrentPrincipal, org: str, body: PersonActBody, request: Request
) -> dict[str, Any]:
    raw = bytes(request.scope.get(gate.BODY_KEY) or b"")
    target = gate.raw_path(request.scope).decode("ascii")
    return await asyncio.to_thread(_create, context, principal, path_id(org), body, target, raw)


def _ask_read(context: HubContext, principal: Principal, org: UUID, body: PullBody) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    scope = _scope(context, user, org)
    with context.pool.connection() as connection, connection.transaction():
        org_rights.require(connection, user, org_rights.ORG_MEMBER, org_id=org)
        if session_agent(connection, principal):
            raise HubError("mode_needs_instruction")
        outside.name(connection, user, org, body.repo.lower(), body.number, scope.now)
        return store.of_page(connection, scope, body.repo.lower(), body.number)


@router.post(PULLS, auth="browser", right="org:member")
async def post_person_pull(context: Context, principal: CurrentPrincipal, org: str, body: PullBody) -> dict[str, Any]:
    return await asyncio.to_thread(_ask_read, context, principal, path_id(org), body)


def _name(context: HubContext, principal: Principal, body: AccountBody) -> dict[str, Any]:
    user, now = cast(UUID, principal.principal_id), context.clock()
    with context.pool.connection() as connection, connection.transaction():
        if session_agent(connection, principal):
            raise HubError("mode_needs_instruction")
        if rights.name(connection, user, body.account_id, now):
            outside.again(connection, user, now)
        else:
            unchanged()
    return {}


@router.put(ACCOUNT, auth="browser", right="user")
async def put_github_account(context: Context, principal: CurrentPrincipal, body: AccountBody) -> dict[str, Any]:
    return await asyncio.to_thread(_name, context, principal, body)


def _ask(context: HubContext, device: UUID, request: UUID, body: AskBody) -> dict[str, Any]:
    now, root = context.clock(), context.config.platform_root_key
    with context.pool.connection() as connection, connection.transaction():
        row = device_requests.asked_write(connection, device, request, now, kind=store.KIND, root_key=root)
        return store.ask(connection, row.id, body.account_id, switches(context.config.features), now)


@router.post(ASK, auth="device", right="device_addressed")
async def ask_person_act(context: Context, principal: ActiveDevice, id: str, body: AskBody) -> dict[str, Any]:
    return await asyncio.to_thread(_ask, context, device_id(principal), path_id(id), body)
