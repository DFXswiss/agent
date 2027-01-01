"""Routes of a release: the reviews of a release pull request of any core repository

- `GET /v1/orgs/{org}/release-reviews?repo=&number=` (`org:member`): `review_page.view`, the state of its release review
  and its security review and what the next start of each reviews; a person starts one with `release_review` of
  `POST /v1/tasks`;
- `GET /v1/me/release-reviews?repo=&number=&part=&before=&limit=` (`user`): `review_page.across`, the same of every
  organization of the caller that keeps the release, and the workgroups of their grants for it, page by page;

and the release approvals of DFXswiss/agent (ADR-1821; feature `merge_requests`):

- `GET /v1/workgroups/{wg}/release-approvals?repo=&number=` (`wg:read`): `approvals.list_requests` and `canary`,
  whether a canary task of the caller would have a model access (`canary.access`, section 13), so the page can say so
  before the approval, and which of the answered requests have their canary (`canary.created`).
- `GET /v1/workgroups/{wg}/release-overview?repo=&number=&part=&before=&limit=&conditions=` (`wg:read`):
  `overview.view`, with `limit` its lists in short, with `part` a page of one of them (`parts`), and with `conditions`
  (1 to 80) only so many conditions of the person's own act.
- `POST /v1/workgroups/{wg}/release-approvals` (`wg:write`, never a session): `approvals.approve`. A person approves
  with their passkey, their agent with full access with a proof of its own key (ADR-5312); no other agent and no
  session gives one (`agents.scope.PRODUCTION_STEPS`).
- `GET /v1/device/release-update` and `POST /v1/device/release-update/report` (`device`, platform devices only, without
  a feature): the update of the calling runner device in a production rollout (`update.order`, `update.report`).

Every route reads and writes the hub's own tables only (ADR-1191): the facts of GitHub come from the job
`release.facts` and `release.overview`.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import Query

from agent_hub.auth.keys import Principal
from agent_hub.db import snapshot
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.features import MERGE_REQUESTS
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.merging import requests
from agent_hub.modes.choice import session_agent
from agent_hub.notifications.rules import publish_rows
from agent_hub.orgs import rights
from agent_hub.personacts.models import CONDITIONS_MAX
from agent_hub.personacts.release import Given
from agent_hub.release import approvals, canary, exception, gate, overview, parts, review_page, update
from agent_hub.release.models import ApprovalBody, UpdateReport
from agent_hub.stream.publish import hint
from agent_hub.workgroups.routes import path_id

router = HubRouter()
APPROVALS = "/v1/workgroups/{wg}/release-approvals"
OVERVIEW = "/v1/workgroups/{wg}/release-overview"
REVIEWS = "/v1/orgs/{org}/release-reviews"
MY_REVIEWS = "/v1/me/release-reviews"
UPDATE = "/v1/device/release-update"
Repo = Annotated[str, Query(pattern=r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}$")]
Number = Annotated[int, Query(ge=1, le=2_147_483_647)]
Conditions = Annotated[int | None, Query(ge=1, le=CONDITIONS_MAX)]
"""How many conditions the person's own act holds, all of them without it."""


def _list(context: HubContext, user: UUID, wg: UUID, repo: str, number: int) -> dict[str, Any]:
    with context.pool.connection() as connection:
        found = approvals.list_requests(connection, user, wg, repo=repo, number=number, now=context.clock())
        org = cast(UUID, rights.wg_org(connection, wg))  # before the click: could the caller's canary run at all
        found["canary"] = {
            "model_access": canary.access(connection, context.config, user, org=org, wg=wg, now=context.clock()),
            "created": canary.created(connection, wg, [item["request_id"] for item in found["requests"]]),
        }
        return found


@router.get(
    APPROVALS, auth="browser", right="wg:read", read_resource="workgroup.release_approvals", feature=MERGE_REQUESTS
)
async def get_release_approvals(
    context: Context,
    principal: CurrentPrincipal,
    wg: str,
    repo: Repo,
    number: Number,
) -> dict[str, Any]:
    return await asyncio.to_thread(_list, context, cast(UUID, principal.principal_id), path_id(wg), repo, number)


def _overview(
    context: HubContext,
    user: UUID,
    wg: UUID,
    repo: str,
    number: int,
    *,
    ask: parts.Asked | None,
    conditions: int | None,
) -> dict[str, Any]:
    def work(connection: Any) -> dict[str, Any]:
        now = context.clock()
        return overview.view(connection, user, wg, repo=repo, number=number, now=now, ask=ask, conditions=conditions)

    return snapshot.read(context.pool, work)  # the checks and the lock are those of the head the answer names


@router.get(
    OVERVIEW, auth="browser", right="wg:read", read_resource="workgroup.release_overview", feature=MERGE_REQUESTS
)
async def get_release_overview(
    context: Context,
    principal: CurrentPrincipal,
    wg: str,
    repo: Repo,
    number: Number,
    *,
    part: str | None = None,
    before: str | None = None,
    limit: str | None = None,
    conditions: Conditions = None,
) -> dict[str, Any]:
    ask, user = parts.asked(part, before, limit), cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_overview, context, user, path_id(wg), repo, number, ask=ask, conditions=conditions)


def _reviews(context: HubContext, user: UUID, org: UUID, repo: str, number: int) -> dict[str, Any]:
    switches = context.config.features
    with context.pool.connection() as connection:
        return review_page.view(connection, org, user, repo=repo, number=number, now=context.clock(), switches=switches)


@router.get(REVIEWS, auth="browser", right="org:member", read_resource="org.release_reviews")
async def get_release_reviews(
    context: Context, principal: CurrentPrincipal, org: str, repo: Repo, number: Number
) -> dict[str, Any]:
    return await asyncio.to_thread(_reviews, context, cast(UUID, principal.principal_id), path_id(org), repo, number)


def _my_reviews(context: HubContext, user: UUID, repo: str, number: int, page: review_page.Page) -> dict[str, Any]:
    now, switches = context.clock(), context.config.features
    with context.pool.connection() as connection:
        return review_page.across(connection, user, repo=repo, number=number, page=page, now=now, switches=switches)


@router.get(MY_REVIEWS, auth="browser", right="user", read_resource="me.release_reviews")
async def get_my_release_reviews(
    context: Context,
    principal: CurrentPrincipal,
    repo: Repo,
    number: Number,
    *,
    part: str | None = None,
    before: str | None = None,
    limit: str | None = None,
) -> dict[str, Any]:
    page, user = review_page.asked_page(part, before, limit), cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_my_reviews, context, user, repo, number, page)


def _approve(context: HubContext, principal: Principal, wg: UUID, body: ApprovalBody) -> dict[str, Any]:
    approval = approvals.Approval(
        target=UUID(body.target),
        seq=body.seq,
        text=body.text,
        proposal_sig=body.proposal_sig,
        credential_id=body.credential_id or "",
        signature=body.signature or "",
        proof=None if body.agent_proof is None else (UUID(body.agent_proof.proof_id), body.agent_proof.signature),
        exception=None if body.exception is None else exception.confirmed((c.name, c.state) for c in body.exception),
        review=body.review,
        act=None if body.act is None else Given(tuple(body.act.passed_over), body.act.request, body.act.account_id),
    )
    with context.pool.connection() as connection:
        with connection.transaction():
            done = approvals.approve(
                connection,
                cast(UUID, principal.principal_id),
                wg,
                approval,
                now=context.clock(),
                rp=gate.relying_of(context.config),
                root_key=context.config.platform_root_key,
                session=session_agent(connection, principal),
                principal=principal,
            )
        if done.refusal is not None:  # raised after the commit, so a request it voided stays void
            raise done.refusal
    publish_rows(list(done.told), context.pool)  # after the commit: telling the person never holds the approval
    if done.released is not None:  # after the commit: the central executor fetches the request the approval released
        hint(done.released.device_id, "request", {"request_id": str(done.released.id)})
    for request in done.ended:  # after the commit as well, so a rolled back approval notes nothing
        requests.note_ended(context.pool, request)
    return cast(dict[str, Any], done.answer)


@router.post(APPROVALS, auth="browser", right="wg:write", feature=MERGE_REQUESTS)
async def post_release_approval(
    context: Context, principal: CurrentPrincipal, wg: str, body: ApprovalBody
) -> dict[str, Any]:
    return await asyncio.to_thread(_approve, context, principal, path_id(wg), body)


def _order(context: HubContext, device: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return {"update": update.order(connection, device, context.clock())}


@router.get(UPDATE, auth="device", right="device", read_resource="device.release_update")
async def get_release_update(context: Context, principal: ActiveDevice) -> dict[str, Any]:
    return await asyncio.to_thread(_order, context, device_id(principal))


def _report(context: HubContext, device: UUID, body: UpdateReport) -> dict[str, Any]:
    with context.pool.connection() as connection, connection.transaction():
        update.report(
            connection,
            device,
            request=body.request,
            state=body.state,
            reason=body.reason,
            exit_code=body.exit,
            runner=body.runner,
            now=context.clock(),
        )
    return {}


@router.post(UPDATE + "/report", auth="device", right="device")
async def post_release_update_report(context: Context, principal: ActiveDevice, body: UpdateReport) -> dict[str, Any]:
    return await asyncio.to_thread(_report, context, device_id(principal), body)
