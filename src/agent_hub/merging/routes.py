"""Routes of merge grants, merge requests and the merge freeze (ADR-1660; feature `merge_requests`):

- The lists of grants, requests and managers answer whole as before, or with `limit`, `before` or `state` one page with
  the total, both of one snapshot (`pages`); the requests also with `repo` and `number`, those of one pull request,
  and the open grants with `person`, those of one person.
- `GET /v1/workgroups/{wg}/merge-grants` (`wg:read`), `POST /v1/workgroups/{wg}/merge-grants` and
  `POST /v1/workgroups/{wg}/merge-grants/{grant}/revoke` (an admin or a live merge manager, never a session): `grants`.
- `GET /v1/workgroups/{wg}/merge-requests` (`wg:read`), `POST /v1/workgroups/{wg}/merge-requests` and
  `POST /v1/workgroups/{wg}/merge-requests/{request}/cancel` (`wg:write` or an active admin of the organization,
  `grants.may_ask`, never a session; a session asks through its operation `github.merge`, `requests.for_task`,
  ADR-1905): `requests`.
- `GET /v1/workgroups/{wg}/pulls/{owner}/{name}/{number}/merge-conditions` (`wg:read`): every condition of the hub's
  merge of a pull request as a tree, `conditions`.
- `GET /v1/orgs/{org}/merge-freeze` (`org:member`) and `PUT /v1/orgs/{org}/merge-freeze` (an admin or a live merge
  manager, never a session): `freeze`.
- `GET /v1/orgs/{org}/merge-managers` (`org:member`), `POST /v1/orgs/{org}/merge-managers` and
  `POST /v1/orgs/{org}/merge-managers/{manager}/end` (`org:admin`, never a session): `managers` (owner decision of
  2026-12-18: the right to set grants and freeze merges for a member who is no admin; every admin has it by the role).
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
from collections.abc import Callable
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub import repo_names
from agent_hub.auth.keys import Principal
from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.ids import is_uuid7
from agent_hub.errors import HubError
from agent_hub.features import HUB_PR_ORCHESTRATION, MERGE_REQUESTS
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.jobs import wake
from agent_hub.merging import basewait, conditions, freeze, grants, managers, pages, requests
from agent_hub.merging.models import FreezeRequest, GrantRequest, ManagerRequest, MergeRequestBody
from agent_hub.modes.choice import session_agent
from agent_hub.prflow import view
from agent_hub.pulls.review_source import HOLD_JOB
from agent_hub.pulls.routes import NAME_RE, NUMBER_MAX, NUMBER_RE, OWNER_RE
from agent_hub.workgroups.routes import path_id

router = HubRouter()
GRANTS = "/v1/workgroups/{wg}/merge-grants"
REQUESTS = "/v1/workgroups/{wg}/merge-requests"
CONDITIONS = "/v1/workgroups/{wg}/pulls/{owner}/{name}/{number}/merge-conditions"
FREEZE = "/v1/orgs/{org}/merge-freeze"
MANAGERS = "/v1/orgs/{org}/merge-managers"
INTENTS = "/v1/orgs/{org}/pr-intents"


def _listed(
    context: HubContext, page: pages.Asked | None, read: Callable[[pages.Connection], dict[str, Any]]
) -> dict[str, Any]:
    """The answer of a merge list. A first page and its `total` are read in one snapshot, so no row that comes or ends
    between the two statements is in only one of them; a page after it has no total and needs only the planner's
    settings (`pages.ORDERED`), the whole list neither."""
    if page is None:
        with context.pool.connection() as connection:
            return read(connection)
    settings = pages.SNAPSHOT if page.window.before is None else pages.ORDERED

    def run() -> dict[str, Any]:
        with context.pool.connection() as connection, connection.transaction():
            connection.execute(settings)
            return read(connection)

    try:
        return run()
    except psycopg.errors.SerializationFailure:
        # another call recorded the first access of the same support person meanwhile: a new snapshot sees it
        return run()


def _grants(context: HubContext, user: UUID, wg: UUID, page: pages.Asked | None) -> dict[str, Any]:
    return _listed(context, page, lambda connection: grants.list_grants(connection, user, wg, page))


def _only_person(person: str | None, state: str | None) -> tuple[str, dict[str, Any]] | None:
    """The query's person, None without one; `400 request_invalid` at `/person` for anything but a UUIDv7, at `/state`
    without `state=open`: only the open grants, at most `grants.MAX_OPEN`, have an index by person."""
    if person is None:
        return None
    if not is_uuid7(person):
        raise HubError("request_invalid", detail={"pointers": ["/person"]})
    if state != grants.STATES[0]:
        raise HubError("request_invalid", detail={"pointers": ["/state"]})
    return grants.only_person(UUID(person))


@router.get(GRANTS, auth="browser", right="wg:read", read_resource="workgroup.merge_grants", feature=MERGE_REQUESTS)
async def get_merge_grants(
    context: Context,
    principal: CurrentPrincipal,
    wg: str,
    *,
    before: str | None = None,
    limit: str | None = None,
    state: str | None = None,
    person: str | None = None,
) -> dict[str, Any]:
    page = pages.asked(before, limit, state, grants.STATES, only=_only_person(person, state))
    return await asyncio.to_thread(_grants, context, cast(UUID, principal.principal_id), path_id(wg), page)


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


def _requests(context: HubContext, user: UUID, wg: UUID, page: pages.Asked | None) -> dict[str, Any]:
    return _listed(context, page, lambda connection: requests.list_requests(connection, user, wg, page))


def _only_pull(repo: str | None, number: str | None) -> tuple[str, dict[str, Any]] | None:
    """The query's pull request, None without one; `400 request_invalid` at `/repo` or `/number` when only one of the
    two is there or one has another form."""
    if repo is None and number is None:
        return None
    owner, _, name = (repo or "").partition("/")
    if not (OWNER_RE.fullmatch(owner) and NAME_RE.fullmatch(name)):
        raise HubError("request_invalid", detail={"pointers": ["/repo"]})
    if number is None or not NUMBER_RE.fullmatch(number) or int(number) > NUMBER_MAX:
        raise HubError("request_invalid", detail={"pointers": ["/number"]})
    return requests.only_pull(f"{owner}/{name}", int(number))


@router.get(REQUESTS, auth="browser", right="wg:read", read_resource="workgroup.merge_requests", feature=MERGE_REQUESTS)
async def get_merge_requests(
    context: Context,
    principal: CurrentPrincipal,
    *,
    wg: str,
    before: str | None = None,
    limit: str | None = None,
    state: str | None = None,
    repo: str | None = None,
    number: str | None = None,
) -> dict[str, Any]:
    page = pages.asked(before, limit, state, requests.STATES, only=_only_pull(repo, number))
    return await asyncio.to_thread(_requests, context, cast(UUID, principal.principal_id), path_id(wg), page)


def _create_request(context: HubContext, principal: Principal, wg: UUID, body: MergeRequestBody) -> dict[str, Any]:
    ended: list[UUID] = []
    with context.pool.connection() as connection, connection.transaction():
        answer = requests.create(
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
            ended=ended,
        )
    for one in ended:  # the hub's request that gave way
        requests.note_ended(context.pool, one)
    return answer


@router.post(REQUESTS, auth="browser", right=("wg:write", "org:admin"), feature=MERGE_REQUESTS)
async def post_merge_request(
    context: Context, principal: CurrentPrincipal, wg: str, body: MergeRequestBody
) -> dict[str, Any]:
    return await asyncio.to_thread(_create_request, context, principal, path_id(wg), body)


def _cancel(context: HubContext, principal: Principal, wg: UUID, request: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection, connection.transaction():
        session = session_agent(connection, principal)
        answer = requests.cancel(
            connection, cast(UUID, principal.principal_id), wg, request, now=context.clock(), session=session
        )
    if answer["state"] == "cancelled":
        requests.note_ended(context.pool, request)
    elif requests.stopped(answer):  # after the commit: the facts may be there already, or come from now on
        basewait.waits()
        basewait.moved()
    return answer


@router.post(REQUESTS + "/{request}/cancel", auth="browser", right=("wg:write", "org:admin"), feature=MERGE_REQUESTS)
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
    user, repo = cast(UUID, principal.principal_id), repo_names.present(f"{owner}/{name}")
    return await asyncio.to_thread(_conditions, context, user, path_id(wg), repo, int(number))


def _freeze(context: HubContext, user: UUID, org: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return freeze.get(connection, user, org)


@router.get(FREEZE, auth="browser", right="org:member", read_resource="org.merge_freeze", feature=MERGE_REQUESTS)
async def get_merge_freeze(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    return await asyncio.to_thread(_freeze, context, cast(UUID, principal.principal_id), path_id(org))


def _put_freeze(context: HubContext, principal: Principal, org: UUID, body: FreezeRequest) -> dict[str, Any]:
    from agent_hub.automerge import hubdecide  # noqa: PLC0415 - auto-merge imports the merging modules it uses

    with context.pool.connection() as connection, connection.transaction():
        answer = freeze.put(
            connection,
            cast(UUID, principal.principal_id),
            org,
            frozen_=body.frozen,
            now=context.clock(),
            session=session_agent(connection, principal),
        )
    if not body.frozen:
        hubdecide.again(every=True)  # after the commit: the links the freeze held are decided again at once
    wake(HOLD_JOB)  # every page names the freeze, or no longer, without waiting for the job's interval
    return answer


@router.put(FREEZE, auth="browser", right="org:member", feature=MERGE_REQUESTS)
async def put_merge_freeze(
    context: Context, principal: CurrentPrincipal, org: str, body: FreezeRequest
) -> dict[str, Any]:
    return await asyncio.to_thread(_put_freeze, context, principal, path_id(org), body)


def _managers(context: HubContext, user: UUID, org: UUID, page: pages.Asked | None) -> dict[str, Any]:
    return _listed(context, page, lambda connection: managers.list_managers(connection, user, org, page))


@router.get(MANAGERS, auth="browser", right="org:member", read_resource="org.merge_managers", feature=MERGE_REQUESTS)
async def get_merge_managers(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    before: str | None = None,
    limit: str | None = None,
    state: str | None = None,
) -> dict[str, Any]:
    page = pages.asked(before, limit, state, managers.STATES)
    return await asyncio.to_thread(_managers, context, cast(UUID, principal.principal_id), path_id(org), page)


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
