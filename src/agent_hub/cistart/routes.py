"""Routes of the starts of heavy checks (docs/platform/pull-request-records.md, "The comments end"; feature
`ci_start_action`; `agent_hub.cistart.store`):

- `POST /v1/workgroups/{wg}/ci-starts` (`wg:write`, never a session): a person's start, stored `open` and answered at
  once; a refusal of the hub's own facts is audited in a transaction of its own (`store.Refused`).
- `GET /v1/workgroups/{wg}/ci-starts?repo=<owner>/<name>&number=<n>[&before=<start>]` (`wg:read`): one page of the
  starts of a pull request, newest first.
- `GET /v1/device/ci-starts` and `POST /v1/device/ci-starts/{start}` (`device:wg`): the open starts of the workgroups
  the device is assigned to and the one end of each by its CI controller (`agent_runner.ci.starts`).
- `GET /v1/device/light-starts` and `POST /v1/device/light-starts/{start}` (`device:session`, switch
  `pull_records_all_repositories`): the open starts a Review 1 record queued for the device that registered it, and
  the one end of each by that device (`agent_hub.cistart.records`,
  `agent_runner.github.light_starts`).

While the feature is off no route exists (`404`, `agent_hub.http.routing`). No route waits for GitHub or a runner:
each reads and writes the hub's own tables only, in one short transaction.
"""

from __future__ import annotations

import asyncio
import re
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import Query

from agent_hub.auth.keys import Principal
from agent_hub.device.keys import ActiveDevice
from agent_hub.errors import HubError
from agent_hub.features import CI_START_ACTION, PULL_RECORDS_ALL_REPOSITORIES
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.modes.choice import session_agent
from agent_hub.pulls.routes import NAME_RE, NUMBER_MAX, NUMBER_RE, OWNER_RE
from agent_hub.records import outside
from agent_hub.workgroups.routes import path_id

from . import records, store
from .models import EndRequest, LightEndRequest, StartRequest

router = HubRouter()
STARTS = "/v1/workgroups/{wg}/ci-starts"
DEVICE = "/v1/device/ci-starts"
LIGHT = "/v1/device/light-starts"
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


def _starts(context: HubContext, user: UUID, wg: UUID, pull: tuple[str, int], before: UUID | None) -> dict[str, Any]:
    with context.pool.connection() as connection:
        now = context.clock()
        return store.list_starts(connection, user, wg, repo=pull[0], number=pull[1], now=now, before=before)


@router.get(STARTS, auth="browser", right="wg:read", read_resource="workgroup.ci_starts", feature=CI_START_ACTION)
async def get_ci_starts(
    context: Context,
    principal: CurrentPrincipal,
    wg: str,
    *,
    repo: Annotated[str | None, Query()] = None,
    number: Annotated[str | None, Query()] = None,
    before: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    wanted, after = _pull(repo, number), _before(before)
    user = cast(UUID, principal.principal_id)
    return await asyncio.to_thread(_starts, context, user, path_id(wg), wanted, after)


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
                    now=now,
                    session=session_agent(connection, principal),
                )
        except store.Refused as refused:
            with connection.transaction():  # the refusal's row outlives the rolled-back transaction of the start
                store.audit_refusal(connection, refused, now)
            raise


@router.post(STARTS, auth="browser", right="wg:write", feature=CI_START_ACTION)
async def post_ci_start(context: Context, principal: CurrentPrincipal, wg: str, body: StartRequest) -> dict[str, Any]:
    return await asyncio.to_thread(_create, context, principal, path_id(wg), body)


@router.get(DEVICE, auth="device", right="device:wg", read_resource="device.ci_starts", feature=CI_START_ACTION)
async def get_device_ci_starts(context: Context, principal: ActiveDevice) -> dict[str, Any]:
    from agent_hub.contexts.routes import _device_work  # noqa: PLC0415 - the contexts routes import the features

    now = context.clock()
    return await _device_work(
        context, principal, lambda connection, view, _device: store.open_starts(connection, view, now), read=True
    )


@router.post(DEVICE + "/{start}", auth="device", right="device:wg", feature=CI_START_ACTION)
async def post_device_ci_start(
    context: Context, principal: ActiveDevice, start: str, body: EndRequest
) -> dict[str, Any]:
    from agent_hub.contexts.routes import _device_work  # noqa: PLC0415 - the contexts routes import the features

    ident, now = path_id(start), context.clock()
    return await _device_work(
        context, principal, lambda connection, view, device: store.end(connection, view, device, ident, body, now=now)
    )


@router.get(
    LIGHT,
    auth="device",
    right="device:session",
    read_resource="device.light_starts",
    feature=PULL_RECORDS_ALL_REPOSITORIES,
)
async def get_device_light_starts(context: Context, principal: ActiveDevice) -> dict[str, Any]:
    """The open starts of a record the device registered (`records.open_starts`); empty while `pull_records` is off,
    since then no record queues one."""
    from agent_hub.contexts.routes import _device_work  # noqa: PLC0415 - the contexts routes import the features

    now = context.clock()
    if not outside.on(context.config.features):
        return {"starts": [], "cut": False}
    return await _device_work(
        context, principal, lambda connection, _view, device: records.open_starts(connection, device, now), read=True
    )


@router.post(LIGHT + "/{start}", auth="device", right="device:session", feature=PULL_RECORDS_ALL_REPOSITORIES)
async def post_device_light_start(
    context: Context, principal: ActiveDevice, start: str, body: LightEndRequest
) -> dict[str, Any]:
    """The one end of a start of a record by the device that registered the record (`records.end`)."""
    from agent_hub.contexts.routes import _device_work  # noqa: PLC0415 - the contexts routes import the features

    ident, now = path_id(start), context.clock()
    return await _device_work(
        context,
        principal,
        lambda connection, _view, device: records.end(connection, device, ident, body.outcome, body.reason, now=now),
    )
