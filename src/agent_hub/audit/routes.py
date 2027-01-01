"""Routes of the audit area (03-api.md section 4.11): `GET /v1/orgs/{org}/audit` (`org:admin` every row of the org,
`org:member` the rows of readable workgroups and the member's own actions) and `GET /v1/orgs/{org}/audit/verify`
(`org:admin`). Semantics of the lists in `agent_hub.audit.query`, of the verification in
`agent_hub.audit.verification` (the stored result of the job `audit.verify`; ADR-1191); unknown, malformed and
forbidden orgs are `404 not_found`. The read log (`read.org.audit`, `read.org.audit.verify`) is written by the
pipeline, after the response - a verification does not see its own read row. `GET /v1/me/audit` (`user`, KOR-24):
the caller's account audit (`read.me.audit`). Both lists take the time window `from`/`to`
(`agent_hub.audit.query.parse_window`, rule E-58) and `sort`; the account list also takes `credential`, the ID of one
own credential record whose versions it answers alone. The org list's filter `target` exists only while the switch
`merge_requests` is on (ADR-1660, owner decision of 2026-12-18).
"""

from __future__ import annotations

import asyncio
import functools
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

from fastapi import Query

from agent_hub.audit import bound, query, verification
from agent_hub.db import snapshot
from agent_hub.errors import HubError
from agent_hub.events import tally, views
from agent_hub.events.routes import parse_count
from agent_hub.features import MERGE_REQUESTS
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.workgroups.routes import path_id

router = HubRouter()


def _list(
    context: HubContext,
    user: UUID,
    org: UUID,
    *,
    filters: dict[str, Any],
    window: query.Window,
    before: str | None,
    limit: int,
    paged: bool,
    counted_task: bool,
    sort: str | None,
) -> dict[str, Any]:
    def work(connection: Any) -> dict[str, Any]:
        return query.list_audit(
            connection,
            org,
            user,
            filters=filters,
            before=before,
            limit=limit,
            window=window,
            key=bound.derive(context.config.signing_key),
            paged=paged,
            counted_task=counted_task,
            sort=sort,
        )

    # one snapshot for the right, the page and its total: with a workgroup's right withdrawn between two statements, the
    # cursor could name a row written after that
    return snapshot.read(context.pool, work)


def _verify(context: HubContext, user: UUID, org: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org)
    opened_by = context.clock() - timedelta(seconds=context.read_log.window)  # as the read log's sweep judges it
    with context.pool.connection() as connection:
        return verification.stored_verification(
            connection, context.signer.key_id, context.signer.public_key, pieces_opened_by=opened_by
        )


@router.get(
    "/v1/orgs/{org}/audit",
    auth="browser",
    right=("org:admin", "org:member"),
    read_resource="org.audit",
    query_features={"target": MERGE_REQUESTS},
)
async def get_audit(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    before: str | None = None,
    limit: str | None = None,
    action: str | None = None,
    actor: str | None = None,
    task: str | None = None,
    session: str | None = None,
    wg: str | None = None,
    on_behalf_of: str | None = None,
    target: str | None = None,
    total: str | None = None,
    start: str | None = Query(default=None, alias="from"),
    end: str | None = Query(default=None, alias="to"),
    sort: str | None = None,
) -> dict[str, Any]:
    org_id = path_id(org)
    count = parse_count(tally.bounded_limit(limit), query.LIST_DEFAULT, 1, query.LIST_MAX)
    filters = query.parse_filters(
        {
            "action": action,
            "actor": actor,
            "task": task,
            "session": session,
            "wg": wg,
            "on_behalf_of": on_behalf_of,
            "target": target,
        }
    )
    window = query.parse_window(start, end)
    if total is not None and (total != "true" or task is None or target is not None or before is not None):
        raise HubError("request_invalid", detail={"pointers": ["/total"]})
    views.order(sort)  # a known order or none
    if sort is not None and target is not None:
        raise HubError("request_invalid", detail={"pointers": ["/sort"]})
    paged = before is not None or limit is not None  # only a request for a page names the total of a history
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(
        functools.partial(
            _list,
            context,
            user,
            org_id,
            filters=filters,
            window=window,
            before=before,
            limit=count,
            paged=paged,
            counted_task=total is not None,
            sort=sort,
        )
    )


@router.get("/v1/orgs/{org}/audit/verify", auth="browser", right="org:admin", read_resource="org.audit.verify")
async def get_audit_verify(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_verify, context, user, path_id(org))


def _account(
    context: HubContext,
    user: UUID,
    *,
    window: query.Window,
    credential: UUID | None,
    before: str | None,
    limit: int,
    counted: bool,
    sort: str | None,
) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return query.list_account_audit(
            connection,
            user,
            before=before,
            limit=limit,
            window=window,
            credential=credential,
            counted=counted,
            sort=sort,
        )


@router.get("/v1/me/audit", auth="browser", right="user", read_resource="me.audit")
async def get_account_audit(
    context: Context,
    principal: CurrentPrincipal,
    *,
    before: str | None = None,
    limit: str | None = None,
    start: str | None = Query(default=None, alias="from"),
    end: str | None = Query(default=None, alias="to"),
    credential: str | None = None,
    sort: str | None = None,
) -> dict[str, Any]:
    """The caller's account audit (`agent_hub.audit.query.list_account_audit`, KOR-24)."""
    count = parse_count(tally.bounded_limit(limit), query.LIST_DEFAULT, 1, query.LIST_MAX)
    window = query.parse_window(start, end)
    # a request for a page names the total, one without none
    counted = before is not None or limit is not None or sort is not None
    record = query.parse_credential(credential)
    views.order(sort)  # a known order or none
    if sort is not None and record is not None:
        raise HubError("request_invalid", detail={"pointers": ["/sort"]})
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(
        functools.partial(
            _account,
            context,
            user,
            window=window,
            credential=record,
            before=before,
            limit=count,
            counted=counted,
            sort=sort,
        )
    )
