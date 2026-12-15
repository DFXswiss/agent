"""Routes of the central repository overview (ADR-1035; 03-api.md section 4.19; the rules live in
`agent_hub.repos.store`). Every route belongs to the feature `repo_overview` (`agent_hub.features`): while it is off
they do not exist.

| Route | Right |
|---|---|
| `GET /v1/orgs/{org}/repo-watches` | `org:member`: the entries of the workgroups the caller reads |
| `POST /v1/orgs/{org}/repo-watches` | `org:admin`: audit `repo_watch.add` |
| `POST /v1/orgs/{org}/repo-watches/{id}/remove` | `org:admin`: audit `repo_watch.remove` |
| `GET /v1/orgs/{org}/repo-overview` | `org:member`: counts, pull requests (`watch`, `pulls`, `release`), changes |

The device reader of ADR-1035 sections 2 to 4 (`GET /v1/device/repo-overview`, `POST /v1/device/repo-overview/{watch}`
and the device hint `repo_overview`) is removed (ADR-1137 section 9): nothing writes the overview's tables any more, and
their rows stay (E-66).

A malformed query value is `400 request_invalid` with its pointer; a malformed path ID, an unknown organization or a
non-member is `404 not_found`; a write by a member who is no admin `403 forbidden`. After a change of the list the
readers of the entry's workgroup get the live frame `repo_overview` (`{org_id, wg_id}`, 03-api.md section 5).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.features import REPO_OVERVIEW
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.repos import store
from agent_hub.stream.publish import Audience, publish
from agent_hub.workgroups.routes import path_id

router = HubRouter()
FRAME = "repo_overview"
UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
B64U = r"^[A-Za-z0-9_-]+$"
WATCH_SEALED_LENGTH = 251
"""The sealed name: nonce (12), the padded text (160) and the tag (16) in b64u (ADR-1035 section 5)."""
MAX_EPOCH = 2**31 - 1
FLAGS = {None: False, "0": False, "1": True}


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class WatchRequest(Closed):
    id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    """Made by the client (04-crypto.md section 1): the sealed name is bound to it."""
    wg_id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    epoch: Annotated[StrictInt, Field(ge=1, le=MAX_EPOCH)]
    sealed: Annotated[StrictStr, Field(pattern=B64U, min_length=WATCH_SEALED_LENGTH, max_length=WATCH_SEALED_LENGTH)]


class EmptyRequest(Closed):
    pass


async def _run[T](context: HubContext, work: Callable[[Any], T]) -> T:
    def run() -> T:
        with transaction(context.pool) as connection:
            return work(connection)

    return await asyncio.to_thread(run)


def _user(principal: Any) -> UUID:
    return cast(UUID, principal.principal_id)


def _invalid(name: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [f"/{name}"]})


def _flag(name: str, value: str | None) -> bool:
    if value not in FLAGS:
        raise _invalid(name)
    return FLAGS[value]


def _time(name: str, text: str) -> datetime:
    try:
        return parse_time(text)
    except CryptoError:
        raise _invalid(name) from None


def _frame(org: UUID, wg: UUID) -> None:
    publish(Audience("org", org), FRAME, {"org_id": str(org), "wg_id": str(wg)}, wg_id=wg)


def _audit(connection: Any, *, user: UUID, action: str, org: UUID, wg: UUID, watch: UUID, now: datetime) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=action,
            result="ok",
            org_id=org,
            wg_id=wg,
            target_kind="repo_watch",
            target_id=str(watch),
            detail={},
        ),
    )


@router.get(
    "/v1/orgs/{org}/repo-watches",
    auth="browser",
    right="org:member",
    read_resource="org.repo_watches",
    feature=REPO_OVERVIEW,
)
async def get_watches(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    user, org_id = _user(principal), path_id(org)

    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org_id)
        return {"watches": store.watches(connection, org_id, user), "max": store.WATCH_MAX}

    return await _run(context, work)


@router.post("/v1/orgs/{org}/repo-watches", auth="browser", right="org:admin", feature=REPO_OVERVIEW)
async def post_watch(body: WatchRequest, context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    user, org_id, now, wg = _user(principal), path_id(org), context.clock(), UUID(body.wg_id)

    def work(connection: Any) -> UUID:
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org_id, write=True)
        watch = store.add_watch(
            connection, org_id, UUID(body.id), wg=wg, epoch=body.epoch, sealed=body.sealed, user=user, now=now
        )
        _audit(connection, user=user, action="repo_watch.add", org=org_id, wg=wg, watch=watch, now=now)
        return watch

    watch = await _run(context, work)
    _frame(org_id, wg)
    return {"id": str(watch)}


@router.post("/v1/orgs/{org}/repo-watches/{id}/remove", auth="browser", right="org:admin", feature=REPO_OVERVIEW)
async def remove_watch(
    id: str, body: EmptyRequest, context: Context, principal: CurrentPrincipal, org: str
) -> dict[str, Any]:
    user, org_id, now, watch = _user(principal), path_id(org), context.clock(), path_id(id)

    def work(connection: Any) -> UUID:
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org_id, write=True)
        wg = store.remove_watch(connection, org_id, watch, user, now)
        if wg is None:
            raise HubError("not_found")
        _audit(connection, user=user, action="repo_watch.remove", org=org_id, wg=wg, watch=watch, now=now)
        return wg

    wg = await _run(context, work)
    _frame(org_id, wg)
    return {"id": id, "removed": True}


@router.get(
    "/v1/orgs/{org}/repo-overview",
    auth="browser",
    right="org:member",
    read_resource="org.repo_overview",
    feature=REPO_OVERVIEW,
)
async def get_overview(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    watch: str | None = None,
    pulls: str | None = None,
    release: str | None = None,
    since: str | None = None,
    after: str | None = None,
) -> dict[str, Any]:
    user, org_id = _user(principal), path_id(org)
    after_id = None
    if after is not None:
        try:
            after_id = path_id(after)
        except HubError:
            raise _invalid("after") from None
        if since is None:
            raise _invalid("since")
    watch_id = None
    if watch is not None:
        try:
            watch_id = path_id(watch)
        except HubError:
            raise _invalid("watch") from None
    with_pulls, release_only = _flag("pulls", pulls), _flag("release", release)
    start = None if since is None else _time("since", since)

    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org_id)
        if start is not None:
            return store.changes(connection, org_id, user, start, watch=watch_id, after=after_id)
        return store.overview(connection, org_id, user, watch=watch_id, pulls=with_pulls, release=release_only)

    return await _run(context, work)
