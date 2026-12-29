"""Routes of the start and re-run of permitted workflows (`agent_hub.workflowruns.store`):

- `POST /v1/orgs/{org}/workflow-run-requests` (`org:member`, never a session): a request, checked and stored `queued`;
  the right it needs depends on its branch (`agent_hub.workflowruns.target`), so it is judged with the target; outside
  the repositories the hub coordinates it is a re-run by an admin of the organization (`outside`, ADR-3800). A
  refusal is audited in a transaction of its own.
- `GET /v1/orgs/{org}/workflow-run-requests/{request}` (`org:member`): its state, its outcome and the run it made.
- `GET /v1/orgs/{org}/workflow-runs?repo=<owner>/<name>[&branch=<branch>]` (`org:member`): the permitted workflows and
  the newest kept runs; of a repository the hub does not coordinate for an admin of the organization alone.
- `GET /v1/orgs/{org}/release-branches` (`org:member`) and `PUT /v1/orgs/{org}/release-branches` (`org:admin`, never a
  session: `403 mode_needs_instruction`; the user's hosted orchestrator for its user): the branches of the organization
  whose runs a session never re-runs outside its own pull requests (`releasebranches`, ADR-3800).

No route waits for GitHub: each reads and writes the hub's own tables only, in one short transaction.
"""

from __future__ import annotations

import asyncio
import re
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import Query, Request

from agent_hub.auth.keys import Principal
from agent_hub.deliveryledger import ledger
from agent_hub.errors import HubError
from agent_hub.features import RECORDS_DECIDE
from agent_hub.ghmirror import ci
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.modes.choice import session_agent
from agent_hub.orchestration.holder import Holder, holder_of
from agent_hub.orgs import rights
from agent_hub.pulls.routes import NAME_RE, OWNER_RE
from agent_hub.workgroups.routes import path_id

from . import releasebranches, store
from .models import ReleaseBranchesRequest, RunRequest

router = HubRouter()
REQUESTS = "/v1/orgs/{org}/workflow-run-requests"
RUNS = "/v1/orgs/{org}/workflow-runs"
RELEASES = "/v1/orgs/{org}/release-branches"
REPO = re.compile(rf"{OWNER_RE.pattern}/{NAME_RE.pattern}")
BRANCH = re.compile(r"[A-Za-z0-9._/-]{1,255}")


def switches(features: Any) -> store.Switches:
    """The switches a request is judged by."""
    return store.Switches(records=bool(features.enabled(RECORDS_DECIDE)), mirror=ci.enabled_in(features))


def _create(
    context: HubContext, principal: Principal, org: UUID, body: RunRequest, holder: Holder | None
) -> dict[str, Any]:
    now = context.clock()
    with context.pool.connection() as connection:
        try:
            with connection.transaction():
                return store.create(
                    connection,
                    cast(UUID, principal.principal_id),
                    org,
                    body,
                    now=now,
                    session=session_agent(connection, principal),
                    switches=switches(context.config.features),
                    holder=holder,
                )
        except store.Refused as refused:
            with connection.transaction():  # the refusal's row outlives the rolled-back transaction of the request
                store.audit_refusal(connection, refused, now)
            raise


@router.post(REQUESTS, auth="browser", right="org:member")
async def post_workflow_run_request(
    context: Context, principal: CurrentPrincipal, org: str, body: RunRequest, request: Request
) -> dict[str, Any]:
    holder = holder_of(principal, request.scope["headers"])
    return await asyncio.to_thread(_create, context, principal, path_id(org), body, holder)


def _show(context: HubContext, user: UUID, org: UUID, request: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return store.show(connection, user, org, request)


@router.get(REQUESTS + "/{request}", auth="browser", right="org:member", read_resource="org.workflow_run_request")
async def get_workflow_run_request(
    context: Context, principal: CurrentPrincipal, org: str, request: str
) -> dict[str, Any]:
    return await asyncio.to_thread(_show, context, cast(UUID, principal.principal_id), path_id(org), path_id(request))


def _overview(context: HubContext, user: UUID, org: UUID, repo: str, branch: str | None) -> dict[str, Any]:
    mirror, hooks = ci.enabled_in(context.config.features), ledger.expected_hooks(context.config)
    with context.pool.connection() as connection:
        return store.overview(
            connection, user, org, repo=repo, branch=branch, now=context.clock(), mirror=mirror, hooks=hooks
        )


@router.get(RUNS, auth="browser", right="org:member", read_resource="org.workflow_runs")
async def get_workflow_runs(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    repo: Annotated[str | None, Query()] = None,
    branch: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    if repo is None or REPO.fullmatch(repo) is None:
        raise HubError("request_invalid", detail={"pointers": ["/repo"]})
    if branch is not None and BRANCH.fullmatch(branch) is None:
        raise HubError("request_invalid", detail={"pointers": ["/branch"]})
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_overview, context, user, path_id(org), repo, branch)


def _releases(context: HubContext, user: UUID, org: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org)
        return releasebranches.answer(connection, org)


@router.get(RELEASES, auth="browser", right="org:member", read_resource="org.release_branches")
async def get_release_branches(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    return await asyncio.to_thread(_releases, context, cast(UUID, principal.principal_id), path_id(org))


def _put_releases(context: HubContext, principal: Principal, org: UUID, body: ReleaseBranchesRequest) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    with context.pool.connection() as connection, connection.transaction():
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org, write=True)
        if session_agent(connection, principal):
            raise HubError("mode_needs_instruction")  # a session never changes the rule that holds its own re-runs
        releasebranches.put(connection, org, user, body.branches, now=context.clock())
        return releasebranches.answer(connection, org)


@router.put(RELEASES, auth="browser", right="org:admin")
async def put_release_branches(
    context: Context, principal: CurrentPrincipal, org: str, body: ReleaseBranchesRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(_put_releases, context, principal, path_id(org), body)
