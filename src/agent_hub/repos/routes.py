"""Routes of the central repository overview (ADR-1035; 03-api.md section 4.19; the rules live in
`agent_hub.repos.store`). Every route belongs to the feature `repo_overview` (`agent_hub.features`): while it is off
they do not exist.

| Route | Right |
|---|---|
| `GET /v1/orgs/{org}/repo-watches` | `org:member`: the entries of the workgroups the caller reads |
| `POST /v1/orgs/{org}/repo-watches` | `org:admin`: audit `repo_watch.add` |
| `POST /v1/orgs/{org}/repo-watches/{id}/remove` | `org:admin`: audit `repo_watch.remove` |
| `GET /v1/orgs/{org}/repo-overview` | `org:member`: counts, pull requests (`watch`, `pulls`, `release`), changes |
| `GET /v1/orgs/{org}/repo-ignores` | `org:member`: the caller's own ignored pull requests (`ignored` of the overview) |
| `POST /v1/orgs/{org}/repo-ignores` | `org:member`: of an entry the caller reads; audit `repo_ignore.add` |
| `POST /v1/orgs/{org}/repo-ignores/{id}/remove` | `org:member`: only the caller's own row; audit `repo_ignore.remove` |
| `GET /v1/device/repo-overview` | `device`: platform devices only (the entries the device reads) |
| `POST /v1/device/repo-overview/{watch}` | `device`: the entry's reader only |

A malformed query value is `400 request_invalid` with its pointer; a malformed path ID, an unknown organization or a
non-member is `404 not_found`; a write by a member who is no admin `403 forbidden`. After a change of the list, and
after a report that changed something, the readers of the entry's workgroup get the live frame `repo_overview`
(`{org_id, wg_id}`, 03-api.md section 5) and the reader device the hint `repo_overview` (a changed list). A change of
a person's ignore list is theirs alone: only that person's browsers get the frame.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.db.pool import transaction
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.features import REPO_OVERVIEW
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.models.dfx import platform_device
from agent_hub.orgs import rights
from agent_hub.repos import store
from agent_hub.stream.publish import Audience, hint, publish
from agent_hub.workgroups.routes import path_id

router = HubRouter()
FRAME = "repo_overview"
HINT = store.HINT
UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$"
B64U = r"^[A-Za-z0-9_-]+$"
TAG_PATTERN = r"^[A-Za-z0-9_-]{43}$"
WATCH_SEALED_LENGTH = 251
"""The sealed name: nonce (12), the padded text (160) and the tag (16) in b64u (ADR-1035 section 5)."""
PULL_SEALED_MAX = 2770
"""The largest sealed body: nonce, 2048 padded bytes and the tag in b64u."""
ERROR_PATTERN = r"^[a-z][a-z0-9_]{0,63}$"
MAX_EPOCH = 2**31 - 1
MAX_PULLS = 500
FLAGS = {None: False, "0": False, "1": True}
CiState = Literal["success", "failure", "pending", "none"]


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


class IgnoreRequest(Closed):
    watch_id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    tag: Annotated[StrictStr, Field(pattern=TAG_PATTERN)]
    """The opaque tag of the pull request (ADR-1035 section 5), the same for the entry's life."""


class Branches(Closed):
    develop: CiState | None
    staging: CiState | None
    main: CiState | None


class SnapshotBody(Closed):
    private: StrictBool
    open_issues: Annotated[StrictInt, Field(ge=0, le=10_000_000)]
    branches: Branches


class LinkTag(Closed):
    epoch: Annotated[StrictInt, Field(ge=1, le=MAX_EPOCH)]
    tag: Annotated[StrictStr, Field(pattern=TAG_PATTERN)]


class PullBody(Closed):
    tag: Annotated[StrictStr, Field(pattern=TAG_PATTERN)]
    state: Literal["open", "merged", "closed"]
    pull_class: Literal["release", "superseded", "draft", "conflict", "red", "ready", "waiting"] = Field(alias="class")
    draft: StrictBool
    release: StrictBool
    counted: StrictBool
    ci: CiState
    mergeable: Literal["clean", "conflict", "unknown"]
    review: Literal["approved", "changes_requested", "review_required", "none"]
    epoch: Annotated[StrictInt, Field(ge=1, le=MAX_EPOCH)]
    sealed: Annotated[StrictStr, Field(pattern=B64U, min_length=16, max_length=PULL_SEALED_MAX)]
    fp: Annotated[StrictStr, Field(pattern=TAG_PATTERN)]
    links: Annotated[list[LinkTag], Field(max_length=64)] = Field(default_factory=list)


class ReportRequest(Closed):
    read_at: StrictStr
    snapshot: SnapshotBody | None = None
    pulls: Annotated[list[PullBody], Field(max_length=MAX_PULLS)] = Field(default_factory=list)
    error: Annotated[StrictStr, Field(pattern=ERROR_PATTERN)] | None = None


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


def _audit(
    connection: Any,
    *,
    user: UUID,
    action: str,
    org: UUID,
    wg: UUID,
    watch: UUID,
    now: datetime,
    kind: str = "repo_watch",
) -> None:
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
            target_kind=kind,
            target_id=str(watch),
            detail={},
        ),
    )


def _hint_reader(context: HubContext, connection: Any, org: UUID, now: datetime) -> UUID | None:
    return store.reader_of(connection, org, context.config.platform_root_key, now, context.config.device_online_seconds)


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

    def work(connection: Any) -> tuple[UUID, UUID | None]:
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org_id, write=True)
        watch = store.add_watch(
            connection, org_id, UUID(body.id), wg=wg, epoch=body.epoch, sealed=body.sealed, user=user, now=now
        )
        _audit(connection, user=user, action="repo_watch.add", org=org_id, wg=wg, watch=watch, now=now)
        return watch, _hint_reader(context, connection, org_id, now)

    watch, reader = await _run(context, work)
    _frame(org_id, wg)
    if reader is not None:
        hint(reader, HINT)
    return {"id": str(watch)}


@router.post("/v1/orgs/{org}/repo-watches/{id}/remove", auth="browser", right="org:admin", feature=REPO_OVERVIEW)
async def remove_watch(
    id: str, body: EmptyRequest, context: Context, principal: CurrentPrincipal, org: str
) -> dict[str, Any]:
    user, org_id, now, watch = _user(principal), path_id(org), context.clock(), path_id(id)

    def work(connection: Any) -> tuple[UUID, UUID | None]:
        rights.require(connection, user, rights.ORG_ADMIN, org_id=org_id, write=True)
        wg = store.remove_watch(connection, org_id, watch, user, now)
        if wg is None:
            raise HubError("not_found")
        _audit(connection, user=user, action="repo_watch.remove", org=org_id, wg=wg, watch=watch, now=now)
        return wg, _hint_reader(context, connection, org_id, now)

    wg, reader = await _run(context, work)
    _frame(org_id, wg)
    if reader is not None:
        hint(reader, HINT)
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
    ignored: str | None = None,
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
    ignored_only = _flag("ignored", ignored)
    start = None if since is None else _time("since", since)

    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org_id)
        if start is not None:
            return store.changes(connection, org_id, user, start, watch=watch_id, after=after_id)
        return store.overview(
            connection, org_id, user, watch=watch_id, pulls=with_pulls, release=release_only, ignored=ignored_only
        )

    return await _run(context, work)


def _own_frame(user: UUID, org: UUID, wg: UUID) -> None:
    """A change of a person's ignore list changes only that person's overview: their browsers read it again."""
    publish(Audience("user", user), FRAME, {"org_id": str(org), "wg_id": str(wg)})


@router.get(
    "/v1/orgs/{org}/repo-ignores",
    auth="browser",
    right="org:member",
    read_resource="org.repo_ignores",
    feature=REPO_OVERVIEW,
)
async def get_ignores(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    user, org_id = _user(principal), path_id(org)

    def work(connection: Any) -> dict[str, Any]:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org_id)
        return {"ignores": store.ignores(connection, org_id, user), "max": store.IGNORE_MAX}

    return await _run(context, work)


@router.post("/v1/orgs/{org}/repo-ignores", auth="browser", right="org:member", feature=REPO_OVERVIEW)
async def post_ignore(body: IgnoreRequest, context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    user, org_id, now, watch = _user(principal), path_id(org), context.clock(), UUID(body.watch_id)

    def work(connection: Any) -> store.Ignored:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org_id, write=True)
        found = store.add_ignore(connection, org_id, user, watch, pull_tag=body.tag, now=now)
        if found.changed:
            _audit(
                connection,
                user=user,
                action="repo_ignore.add",
                org=org_id,
                wg=found.wg_id,
                watch=found.id,
                now=now,
                kind="repo_ignore",
            )
        return found

    found = await _run(context, work)
    if found.changed:
        _own_frame(user, org_id, found.wg_id)
    return {"id": str(found.id), "added": found.changed}


@router.post("/v1/orgs/{org}/repo-ignores/{id}/remove", auth="browser", right="org:member", feature=REPO_OVERVIEW)
async def remove_ignore(
    id: str, body: EmptyRequest, context: Context, principal: CurrentPrincipal, org: str
) -> dict[str, Any]:
    user, org_id, now, ignore = _user(principal), path_id(org), context.clock(), path_id(id)

    def work(connection: Any) -> store.Ignored:
        rights.require(connection, user, rights.ORG_MEMBER, org_id=org_id, write=True)
        found = store.remove_ignore(connection, org_id, user, ignore, now)
        if found is None:
            raise HubError("not_found")
        _audit(
            connection,
            user=user,
            action="repo_ignore.remove",
            org=org_id,
            wg=found.wg_id,
            watch=ignore,
            now=now,
            kind="repo_ignore",
        )
        return found

    found = await _run(context, work)
    _own_frame(user, org_id, found.wg_id)
    return {"id": id, "removed": True}


@router.get(
    "/v1/device/repo-overview",
    auth="device",
    right="device",
    read_resource="device.repo_overview",
    feature=REPO_OVERVIEW,
)
async def get_assigned(context: Context, principal: ActiveDevice) -> dict[str, Any]:
    device, now = device_id(principal), context.clock()

    def work(connection: Any) -> dict[str, Any]:
        if not platform_device(connection, device):
            raise HubError("forbidden")
        return store.assigned(
            connection, device, context.config.platform_root_key, now, context.config.device_online_seconds
        )

    return await _run(context, work)


def _report(body: ReportRequest) -> store.Report:
    snapshot = None
    if body.snapshot is not None:
        branches = body.snapshot.branches
        snapshot = store.Snapshot(
            body.snapshot.private,
            body.snapshot.open_issues,
            {"develop": branches.develop, "staging": branches.staging, "main": branches.main},
        )
    pulls = tuple(
        store.Pull(
            item.tag,
            item.state,
            item.pull_class,
            item.draft,
            item.release,
            item.counted,
            item.ci,
            item.mergeable,
            item.review,
            item.epoch,
            item.sealed,
            item.fp,
            tuple((link.epoch, link.tag) for link in item.links),
        )
        for item in body.pulls
    )
    if len({pull.tag for pull in pulls}) != len(pulls):
        raise _invalid("pulls")
    return store.Report(_time("read_at", body.read_at), snapshot, pulls, body.error)


@router.post("/v1/device/repo-overview/{watch}", auth="device", right="device", feature=REPO_OVERVIEW)
async def post_report(watch: str, body: ReportRequest, context: Context, principal: ActiveDevice) -> dict[str, Any]:
    device, now, watch_id = device_id(principal), context.clock(), path_id(watch)
    found = _report(body)

    def work(connection: Any) -> store.Reported:
        if not platform_device(connection, device):
            raise HubError("forbidden")
        return store.report(
            connection,
            device,
            watch_id,
            found,
            root_key=context.config.platform_root_key,
            now=now,
            online_seconds=context.config.device_online_seconds,
        )

    reported = await _run(context, work)
    if reported.changed:
        _frame(reported.org_id, reported.wg_id)
    return {"changed": reported.changed}
