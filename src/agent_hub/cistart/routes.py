"""Routes of the starts of checks (docs/platform/pull-request-records.md, "The comments end"; feature
`ci_start_action`; `agent_hub.cistart.store`):

- `POST /v1/workgroups/{wg}/ci-starts` (`wg:write` or an admin of the organization, never a session): a
  person's start, stored `open` and answered at once; a refusal of the hub's own facts is audited in a transaction of
  its own (`store.Refused`).
- `GET /v1/workgroups/{wg}/ci-starts?repo=<owner>/<name>&number=<n>[&before=<start>][&limit=<n>]` (`wg:read` or an
  admin of the organization): one page of the starts of a pull request, newest first, `store.SHOWN` without `limit`,
  at most `store.SHOWN_MAX`, with the total of its starts, both from one snapshot.
- `GET /v1/device/ci-starts` and `POST /v1/device/ci-starts/{start}` (`device:wg`): the open starts of the workgroups
  the device is assigned to and the one end of each by its CI controller (`agent_runner.ci.starts`).

While the feature is off no route exists (`404`, `agent_hub.http.routing`). No route waits for GitHub or a runner:
each reads and writes the hub's own tables only, in one short transaction.
"""

from __future__ import annotations

import asyncio
import re
from typing import Annotated, Any, cast
from uuid import UUID

import psycopg
from fastapi import Query

from agent_hub.auth.keys import Principal
from agent_hub.cicontrol import PLAN_JOB, lead
from agent_hub.device.access import DeviceView
from agent_hub.device.keys import ActiveDevice
from agent_hub.errors import HubError
from agent_hub.events.routes import parse_count
from agent_hub.features import CI_START_ACTION, RECORDS_DECIDE
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.jobs import wake
from agent_hub.modes.choice import session_agent
from agent_hub.pulls.routes import NAME_RE, NUMBER_MAX, NUMBER_RE, OWNER_RE
from agent_hub.records import outside
from agent_hub.workgroups.routes import path_id

from . import store
from .models import EndRequest, StartRequest

router = HubRouter()
STARTS = "/v1/workgroups/{wg}/ci-starts"
DEVICE = "/v1/device/ci-starts"
REPO = re.compile(rf"{OWNER_RE.pattern}/{NAME_RE.pattern}")
"""`owner/name`, with the path patterns of the core pull requests' routes (`agent_hub.pulls.routes`)."""


def _pull(repo: str | None, number: str | None) -> tuple[str, int]:
    """The query's pull request; `400 request_invalid` at `/repo` or `/number` otherwise."""
    if repo is None or REPO.fullmatch(repo) is None:
        raise HubError("request_invalid", detail={"pointers": ["/repo"]})
    if number is None or not NUMBER_RE.fullmatch(number) or not 0 < int(number) <= NUMBER_MAX:
        raise HubError("request_invalid", detail={"pointers": ["/number"]})
    return repo, int(number)


def _before(before: str | None) -> UUID | None:
    """The query's `before`, a start's ID; `400 request_invalid` at `/before` otherwise."""
    if before is None:
        return None
    try:
        return path_id(before)
    except HubError:
        raise HubError("request_invalid", detail={"pointers": ["/before"]}) from None


def _limit(limit: str | None) -> int:
    """The query's `limit`, `store.SHOWN` without one; `400 request_invalid` at `/limit` otherwise. A text longer than
    `store.SHOWN_MAX` is refused before the conversion, which does not convert a text of thousands of digits."""
    if limit is not None and len(limit) > len(str(store.SHOWN_MAX)):
        raise HubError("request_invalid", detail={"pointers": ["/limit"]})
    try:
        return parse_count(limit, store.SHOWN, 1, store.SHOWN_MAX)
    except HubError:
        raise HubError("request_invalid", detail={"pointers": ["/limit"]}) from None


def _starts(
    context: HubContext, user: UUID, wg: UUID, pull: tuple[str, int], *, before: UUID | None, limit: int
) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        # one snapshot for the page and its total
        with context.pool.connection() as connection, connection.transaction():
            connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            now = context.clock()
            return store.list_starts(
                connection, user, wg, repo=pull[0], number=pull[1], now=now, before=before, limit=limit
            )

    try:
        return run()
    except psycopg.errors.SerializationFailure:
        # another call recorded the first access of the same support person meanwhile: a new snapshot sees it
        return run()


@router.get(STARTS, auth="browser", right="wg:read", read_resource="workgroup.ci_starts", feature=CI_START_ACTION)
async def get_ci_starts(
    context: Context,
    principal: CurrentPrincipal,
    wg: str,
    *,
    repo: Annotated[str | None, Query()] = None,
    number: Annotated[str | None, Query()] = None,
    before: Annotated[str | None, Query()] = None,
    limit: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    wanted, after, count = _pull(repo, number), _before(before), _limit(limit)
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_starts, context, user, path_id(wg), wanted, before=after, limit=count)


def _create(context: HubContext, principal: Principal, wg: UUID, body: StartRequest) -> dict[str, Any]:
    now = context.clock()
    with context.pool.connection() as connection:
        try:
            with connection.transaction():
                return store.create(
                    connection,
                    cast(UUID, principal.principal_id),
                    wg,
                    repo=body.repo,
                    number=body.number,
                    head_sha=body.head_sha,
                    checks=body.checks,
                    rerun=body.rerun,
                    past_review=body.past_review,
                    beyond=outside.on(context.config.features),
                    now=now,
                    session=session_agent(connection, principal),
                    records=context.config.features.enabled(RECORDS_DECIDE),
                )
        except store.Refused as refused:
            with connection.transaction():  # the refusal's row outlives the rolled-back transaction of the start
                store.audit_refusal(connection, refused, now)
            raise


@router.post(STARTS, auth="browser", right="wg:write", feature=CI_START_ACTION)
async def post_ci_start(context: Context, principal: CurrentPrincipal, wg: str, body: StartRequest) -> dict[str, Any]:
    made = await asyncio.to_thread(_create, context, principal, path_id(wg), body)
    wake(PLAN_JOB)  # the hub's CI controller takes the start now, not at its next interval (KONZEPT E-105)
    return made


@router.get(DEVICE, auth="device", right="device:wg", read_resource="device.ci_starts", feature=CI_START_ACTION)
async def get_device_ci_starts(context: Context, principal: ActiveDevice) -> dict[str, Any]:
    from agent_hub.contexts.routes import _device_work  # noqa: PLC0415 - the contexts routes import the features

    now = context.clock()

    def work(connection: Any, view: DeviceView, device: UUID) -> tuple[dict[str, Any], UUID, set[str]]:
        starts = store.open_starts(connection, view, context.clock)
        return starts, device, {org for org, _wg in view.assigned()}

    answer, device, orgs = await _device_work(context, principal, work, read=True)
    # the hub's own controller waits while one of a platform device asks
    await asyncio.to_thread(lead.heard, context.pool, device, orgs, now)
    return answer


@router.post(DEVICE + "/{start}", auth="device", right="device:wg", feature=CI_START_ACTION)
async def post_device_ci_start(
    context: Context, principal: ActiveDevice, start: str, body: EndRequest
) -> dict[str, Any]:
    from agent_hub.contexts.routes import _device_work  # noqa: PLC0415 - the contexts routes import the features

    ident, now = path_id(start), context.clock()
    return await _device_work(
        context, principal, lambda connection, view, device: store.end(connection, view, device, ident, body, now=now)
    )
