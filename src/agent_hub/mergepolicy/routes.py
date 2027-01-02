"""Routes of the merge constraints the hub keeps of a workgroup (ADR-1316 D-7, `agent_hub.mergepolicy.constraints`):

- `GET /v1/workgroups/{wg}/merge-constraints` (`wg:read`): the kept constraints, the newest settings event and as
  `state` what the hub keeps for it (`agent_hub.mergepolicy.kept`);
- `PUT /v1/workgroups/{wg}/merge-constraints` (`wg:write`, never a session): a person's publication, sent by the web
  client and the agent tool after every save of the settings, and again at any time to repair one that was lost.

A publication the hub accepts lets it take up the merges that waited for the constraints again by itself
(`agent_hub.automerge.hubdecide.again`), and one it refuses for its author or as a dispute tells the organization's
admins (`agent_hub.notifications.constraints`). One that sets or disputes the kept constraints reaches the open pages of
the workgroup's readers as the live frame `merge_constraints` (`constraints.announce`). All of it runs after the
transaction and costs the request no statement.

No device publishes them (KONZEPT E-88, ADR-1316: a device coordinates nothing): a workgroup no person published has
its finished links wait `constraints_unjudged` (WP-29a: no device merges).

Every route reads and writes the hub's own tables only, by a key or an index (ADR-1191, hub-call inventory M60).
"""

from __future__ import annotations

import asyncio
from typing import Any, cast
from uuid import UUID

from agent_hub.auth.keys import Principal
from agent_hub.automerge import hubdecide
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.mergepolicy import constraints
from agent_hub.mergepolicy.models import ConstraintsBody
from agent_hub.modes.choice import session_agent
from agent_hub.notifications import constraints as alarm
from agent_hub.workgroups.routes import path_id

router = HubRouter()
CONSTRAINTS = "/v1/workgroups/{wg}/merge-constraints"
ALARMS = frozenset({constraints.NOT_AUTHOR, constraints.MISMATCH, constraints.NOT_OF_EVENT, constraints.UNBOUND})
"""The refusals of a publication after which the workgroup's merges stay held until a person acts
(`agent_hub.notifications.constraints`)."""


def _read(context: HubContext, user: UUID, wg: UUID) -> dict[str, Any]:
    with context.pool.connection() as connection:
        return constraints.read(connection, user, wg)


@router.get(CONSTRAINTS, auth="browser", right="wg:read", read_resource="workgroup.merge_constraints")
async def get_merge_constraints(context: Context, principal: CurrentPrincipal, wg: str) -> dict[str, Any]:
    return await asyncio.to_thread(_read, context, cast(UUID, principal.principal_id), path_id(wg))


def _publish(context: HubContext, principal: Principal, wg: UUID, body: ConstraintsBody) -> dict[str, Any]:
    try:
        with context.pool.connection() as connection, connection.transaction():
            published = constraints.publish_user(
                connection,
                cast(UUID, principal.principal_id),
                wg,
                scope_seq=body.scope_seq,
                event_id=None if body.event_id is None else UUID(body.event_id),
                constraints=body.constraints(),
                now=context.clock(),
                session=session_agent(connection, principal),
            )
        # after the commit, also of a dispute: the open pages of the workgroup's readers read the state again
        if published.changed:
            constraints.announce(published.org, wg)
        # a dispute is committed first and answered as a conflict after (`constraints.answer`)
        answer = constraints.answer(published)
    except HubError as error:
        if (error.detail or {}).get("reason") in ALARMS:
            alarm.told_now(wg)  # the organization's admins, on the notification worker
        raise
    # after the commit: the merges that waited for the constraints, or were refused only for them, are decided again at
    # once by the hub itself
    hubdecide.again(wg=wg)
    return answer


@router.put(CONSTRAINTS, auth="browser", right="wg:write")
async def put_merge_constraints(
    context: Context, principal: CurrentPrincipal, wg: str, body: ConstraintsBody
) -> dict[str, Any]:
    return await asyncio.to_thread(_publish, context, principal, path_id(wg), body)
