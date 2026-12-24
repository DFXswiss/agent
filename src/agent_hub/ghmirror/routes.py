"""Routes of the mapping of a GitHub owner to a platform organization (ADR-2032 S3b, 03-api.md section 4.17;
`agent_hub.ghmirror.owners`), only while the switch `github_owner_map` is on (`404 not_found` while it is off).

| Route | Right |
|---|---|
| `PUT /v1/orgs/{org}/github-owners/{owner}` | `org:admin`: the organization asks for the owner (`owners.request`) |
| `POST /v1/platform/github-owners/{owner}/confirm` | `platform:operator`: confirms the request (`owners.confirm`) |
| `DELETE /v1/orgs/{org}/github-owners/{owner}` | an admin of the organization or an operator ends it (`owners.end`) |

`{owner}` is the GitHub owner's login, compared in lower case like every login of the hub's GitHub tables. Each route is
one transaction and makes no request to GitHub. Its statements: the right (`rights.require` reads the member's role,
`fleet.is_admin` the operator's role; the end reads the operator's role and, for an admin, the member's role as well),
the open row by the partial unique index `gh_owner_map_open` (`FOR UPDATE`), its one insert or update by the primary
key, and the audit row, which `agent_hub.audit.chain.append_audit` writes in three statements (the audit lock, the
chain's head and the insert): at most six for the request and the confirmation, seven for an admin's end. A repeated
request or confirmation reads the right and the open row and writes nothing (two). A request whose insert lost the
race reads the open row once more and writes no audit row (four). A refused right takes two
for the request (the member's role and whether the organization exists, `rights.require`), one for the confirmation
(the operator's role) and three for the end (the operator's role, the member's role and whether the organization
exists). The answer is `{id, owner, org_id, confirmed}`, and `ended` for the end; the
confirmation names the request it confirms by that `id` in its body.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import Path
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.features import GITHUB_OWNER_MAP
from agent_hub.ghmirror import owners
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.platform.fleet import is_admin
from agent_hub.workgroups.routes import path_id

router = HubRouter()
OPERATOR_ROLES = ("operator",)
OWNER_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9-]{0,38}$"
"""A GitHub login, as `POST /v1/platform/github-hooks` takes it (`agent_hub.webhooks.routes.HookRequest`)."""
Owner = Annotated[str, Path(pattern=OWNER_PATTERN)]


class EmptyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
"""A UUIDv7 in lower case (`contracts/common.json#/$defs/uuid`)."""


class ConfirmRequest(BaseModel):
    """Body of `POST /v1/platform/github-owners/{owner}/confirm`: the `id` of the request the operator verified."""

    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]


async def _in_transaction[T](context: HubContext, work: Callable[[Any], T]) -> T:
    def run() -> T:
        with transaction(context.pool) as connection:
            return work(connection)

    return await asyncio.to_thread(run)


def _user(principal: Any) -> UUID:
    return cast(UUID, principal.principal_id)


@router.put("/v1/orgs/{org}/github-owners/{owner}", auth="browser", right="org:admin", feature=GITHUB_OWNER_MAP)
async def put_owner(
    org: str, owner: Owner, body: EmptyRequest, context: Context, principal: CurrentPrincipal
) -> dict[str, Any]:
    org_id, user, now, login = path_id(org), _user(principal), context.clock(), owner.lower()

    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org_id, write=True)
        return owners.request(connection, org_id, login, user, now)

    return await _in_transaction(context, work)


@router.post(
    "/v1/platform/github-owners/{owner}/confirm", auth="browser", right="platform:operator", feature=GITHUB_OWNER_MAP
)
async def post_confirm(
    owner: Owner, body: ConfirmRequest, context: Context, principal: CurrentPrincipal
) -> dict[str, Any]:
    user, now, login, request_id = _user(principal), context.clock(), owner.lower(), UUID(body.request_id)

    def work(connection: Any) -> dict[str, Any]:
        if not is_admin(connection, user, OPERATOR_ROLES):
            raise HubError("forbidden")
        return owners.confirm(connection, login, request_id, user, now)

    return await _in_transaction(context, work)


@router.delete("/v1/orgs/{org}/github-owners/{owner}", auth="browser", right="user", feature=GITHUB_OWNER_MAP)
async def delete_owner(org: str, owner: Owner, context: Context, principal: CurrentPrincipal) -> dict[str, Any]:
    org_id, user, now, login = path_id(org), _user(principal), context.clock(), owner.lower()

    def work(connection: Any) -> dict[str, Any]:
        if not is_admin(connection, user, OPERATOR_ROLES):
            rights.require(connection, user, rights.ORG_ADMIN, org_id=org_id, write=True)
        return owners.end(connection, org_id, login, user, now)

    return await _in_transaction(context, work)
