"""Routes of the core repositories' pull requests (ADR-1137 section 7; 03-api.md section 4.20; the reads live in
`agent_hub.pulls.read`). No feature switch (ADR-1137 is the repair of ADR-1035).

| Route | Right |
|---|---|
| `GET /v1/orgs/{org}/pulls/summary` | `org:member`: read resource `org.pulls_summary` |
| `GET /v1/orgs/{org}/pulls` | `org:member`: read resource `org.pulls` |
| `GET /v1/orgs/{org}/pulls/changes` | `org:member`: read resource `org.pull_changes` |
| `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` | `org:member`: read resource `org.pull` |

A member of any organization reads that organization's rows; only the organization of `AGENT_HUB_CORE_REPOS_ORG` has
any (the job `pulls.sync_repos`), every other one answers empty. A malformed query value is `400 request_invalid` with
its pointer; a malformed path value, an unknown organization, a non-member or an unknown pull request is
`404 not_found`. Each route observes the time of its read in `agent_hub.pulls.metrics.READ_SECONDS`.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import Query

from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.pulls import read
from agent_hub.pulls.metrics import READ_SECONDS
from agent_hub.workgroups.routes import path_id

router = HubRouter()
FLAGS = {"0": False, "1": True}
STATES = ("open", "merged", "closed")
MERGEABLE = ("clean", "conflict")
REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
ALIAS_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
OWNER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
AUTHOR_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\[\]-]{0,99}")
NUMBER_RE = re.compile(r"[1-9][0-9]{0,9}")
NUMBER_MAX = 2**31 - 1


def _invalid(name: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [f"/{name}"]})


def _choice(name: str, value: str | None, allowed: tuple[str, ...]) -> str | None:
    if value is not None and value not in allowed:
        raise _invalid(name)
    return value


def _flag(name: str, value: str | None) -> bool | None:
    if value is None:
        return None
    if value not in FLAGS:
        raise _invalid(name)
    return FLAGS[value]


def _match(name: str, value: str | None, *patterns: re.Pattern[str]) -> str | None:
    if value is not None and not any(pattern.fullmatch(value) for pattern in patterns):
        raise _invalid(name)
    return value


def _id(name: str, value: str | None) -> UUID | None:
    if value is None:
        return None
    try:
        return path_id(value)
    except HubError:
        raise _invalid(name) from None


def _since(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        return parse_time(value)
    except CryptoError:
        raise _invalid("since") from None


async def _read[T](context: HubContext, principal: Any, org: str, route: str, work: Callable[[Any, UUID], T]) -> T:
    """Check the right and run `work` in one transaction; the time of both goes into the histogram."""
    user, org_id = cast(UUID, principal.principal_id), path_id(org)

    def run() -> T:
        started = time.perf_counter()
        try:
            with transaction(context.pool) as connection:
                rights.require(connection, user, rights.ORG_MEMBER, org_id=org_id)
                return work(connection, org_id)
        finally:
            READ_SECONDS.observe(route, time.perf_counter() - started)

    return await asyncio.to_thread(run)


@router.get("/v1/orgs/{org}/pulls/summary", auth="browser", right="org:member", read_resource="org.pulls_summary")
async def get_summary(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    return await _read(context, principal, org, "summary", read.summary)


@router.get("/v1/orgs/{org}/pulls", auth="browser", right="org:member", read_resource="org.pulls")
async def get_pulls(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    repo: str | None = None,
    state: str | None = None,
    pull_class: Annotated[str | None, Query(alias="class")] = None,
    mergeable: str | None = None,
    merge_ready: str | None = None,
    release: str | None = None,
    author: str | None = None,
    task: str | None = None,
    after: str | None = None,
) -> dict[str, Any]:
    found = read.Filter(
        repo=None if repo is None else cast(str, _match("repo", repo, REPO_RE, ALIAS_RE)).lower(),
        state=_choice("state", state, STATES) or "open",
        pull_class=_choice("class", pull_class, read.CLASSES),
        mergeable=_choice("mergeable", mergeable, MERGEABLE),
        merge_ready=_flag("merge_ready", merge_ready),
        release=bool(_flag("release", release)),
        author=_match("author", author, AUTHOR_RE),
        no_task=_choice("task", task, ("none",)) is not None,
        after=_id("after", after),
    )
    return await _read(
        context, principal, org, "pulls", lambda connection, org_id: read.pulls(connection, org_id, found)
    )


@router.get("/v1/orgs/{org}/pulls/changes", auth="browser", right="org:member", read_resource="org.pull_changes")
async def get_changes(
    context: Context, principal: CurrentPrincipal, org: str, *, since: str | None = None, after: str | None = None
) -> dict[str, Any]:
    start, after_id = _since(since), _id("after", after)
    if start is not None and after_id is not None:
        raise _invalid("after")
    return await _read(
        context,
        principal,
        org,
        "changes",
        lambda connection, org_id: read.changes(connection, org_id, since=start, after=after_id),
    )


@router.get(
    "/v1/orgs/{org}/pulls/{owner}/{name}/{number}", auth="browser", right="org:member", read_resource="org.pull"
)
async def get_pull(
    context: Context, principal: CurrentPrincipal, *, org: str, owner: str, name: str, number: str
) -> dict[str, Any]:
    if not (OWNER_RE.fullmatch(owner) and NAME_RE.fullmatch(name) and NUMBER_RE.fullmatch(number)):
        raise HubError("not_found")
    if int(number) > NUMBER_MAX:
        raise HubError("not_found")
    full_name, wanted = f"{owner}/{name}".lower(), int(number)
    return await _read(
        context, principal, org, "pull", lambda connection, org_id: read.pull(connection, org_id, full_name, wanted)
    )
