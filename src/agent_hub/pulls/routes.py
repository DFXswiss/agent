"""Routes of the core repositories' pull requests (ADR-1137 section 7; 03-api.md section 4.20; the reads live in
`agent_hub.pulls.read`). No feature switch (ADR-1137 is the repair of ADR-1035), except the field `decision` of one
pull request, the stored decision of ADR-1869 part 1, which only the switches `pull_decision_read` and
`e93_agent_db_authority` add together (with `e93_agent_db_authority` off nothing keeps the rows fresh).

| Route | Right |
|---|---|
| `GET /v1/orgs/{org}/pulls/summary` | `org:member`: read resource `org.pulls_summary` |
| `GET /v1/orgs/{org}/pulls` | `org:member`: read resource `org.pulls` |
| `GET /v1/orgs/{org}/pulls/changes` | `org:member`: read resource `org.pull_changes` |
| `GET /v1/orgs/{org}/pulls/{owner}/{name}/{number}` | `org:member`: read resource `org.pull` |
| `GET /v1/orgs/{org}/pulls/ignores` | `org:member`: read resource `org.pull_ignores` (the caller's own rows) |
| `POST /v1/orgs/{org}/pulls/ignores` | `org:member`: audit `pull_ignore.add` |
| `POST /v1/orgs/{org}/pulls/ignores/{id}/remove` | `org:member`, the caller's own row: audit `pull_ignore.remove` |
| `GET /v1/orgs/{org}/pulls/open-counts` | `org:member`: read resource `org.pull_open_counts` (ADR-1516) |
| `GET /v1/orgs/{org}/pulls/open-list` | `org:member`: read resource `org.pull_open_list` (ADR-1516 section 5) |
| `GET /v1/orgs/{org}/pulls/open-all` | `org:member`: read resource `org.pull_open_all` (ADR-1516 section 10) |
| `GET /v1/orgs/{org}/pulls/open-history` | `org:member`: read resource `org.pull_open_history` (`pulls.course`) |
| `GET /v1/orgs/{org}/pulls/states` | `org:member`: read resource `org.pull_states` (`pulls.states`) |
| `GET /v1/orgs/{org}/pull-overview` | `org:member`: read resource `org.pull_overview` (ADR-1516) |
| `PUT /v1/orgs/{org}/pull-overview` | `org:admin`: audit `org.pull_overview` (ADR-1516) |
| `GET /v1/orgs/{org}/github/{owner}` | `org:member`: read resource `org.github` (ADR-2895) |
| `GET /v1/orgs/{org}/github/{owner}/entries` | `org:member`: read resource `org.github_entries` (ADR-2895) |

The open pull request overview of ADR-1516 (`agent_hub.pulls.overview`): `open-counts` answers, per repository of the
organization's setting in its order, the pull requests GitHub lists as open, or null where no current read of that
organization holds them; `open-list` answers one page of exactly those pull requests of one repository of the setting
(`repo`, `owner/name` in any case; `after`, the number of the last row of the page before). These two, `open-all` and
`open-history` answer only what the hub's jobs stored (ADR-1516 section 13, KONZEPT E-101), each from one state of the
database; `wg` and `person` name their scope (`agent_hub.pulls.overview`). The `PUT` of the setting
sends the frame `pulls` after the commit, and the job
`pulls.sync_overview` writes the reader's list of the core organization within a second
(`agent_hub.pulls.sync.sync_overview`), so the page and the reader follow the setting without a deploy and the save
waits for no lock of that list (ADR-1191 V51). A repository the save removes is out of the authorized scope and the
reader's reads at the save's commit (`agent_hub.github_access.IN_EFFECT`); the answer of both routes says in
`list_pending` whether the list still lags the setting (null for an organization whose setting feeds no list).

A member of any organization reads that organization's rows; only the organization of `AGENT_HUB_CORE_REPOS_ORG` has
any (the job `pulls.sync_repos`), every other one answers empty. A malformed query value is `400 request_invalid` with
its pointer; a malformed path value, an unknown organization, a non-member or an unknown pull request is
`404 not_found`. Each read route, the ignore list included (label `ignores`), observes the time of its read in
`agent_hub.pulls.metrics.READ_SECONDS`.

While the switch `pull_records` is on, the answer of one pull request also holds the counts of its records and its
records at the head (`counts`, `head_records`, `agent_hub.records.store.pull_extension`, read in the same
transaction); off, the answer is the one before. The routes of the records themselves are `agent_hub.records.routes`.
Where the hub keeps the mirror of the checks, it also names the entries of the head that only show something
(`displays`, `agent_hub.ghmirror.displays`, up to two more statements in the same transaction: `HEAD`, and `SENT` where
there are some).

Each read is the caller's: the pull requests the caller ignores (ADR-1035 amendment 1, `agent_hub.pulls.ignores`) are
left out (`ignored=0`, the default) or listed alone (`ignored=1`) - in the list and the feed; the summary leaves them
out of its counts and names how many it left out. Only `counted_as` of the list, the pull requests behind a count of the
overview page of a GitHub owner, holds them beside the others, as that count does.
"""

from __future__ import annotations

import asyncio
import re
import time
from collections.abc import Callable
from datetime import datetime
from types import MappingProxyType
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import Query
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr

from agent_hub import features
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.coordinator import nextstore
from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.db.pool import transaction
from agent_hub.errors import HubError
from agent_hub.events.routes import parse_count
from agent_hub.ghmirror import ci, displays
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.pulls import age as pull_age
from agent_hub.pulls import course, every, frames, history, ignores, lists, overview, persons, read, shown, states, sync
from agent_hub.pulls import owner as owner_page
from agent_hub.pulls.metrics import READ_SECONDS
from agent_hub.records import store as records_store
from agent_hub.workgroups.routes import path_id

router = HubRouter()
FLAGS = {"0": False, "1": True}
STATES = ("open", "merged", "closed")
MERGEABLE = ("clean", "conflict")
REPO_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
ALIAS_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")
OWNER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}")
POSITION_RE = re.compile(r"[1-9][0-9]{0,6}")
NAME_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")
AUTHOR_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._\[\]-]{0,99}")
NUMBER_RE = re.compile(r"[1-9][0-9]{0,9}")
NUMBER_MAX = 2**31 - 1


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class IgnoreRequest(Closed):
    repo: Annotated[StrictStr, Field(pattern=f"^(?:{REPO_RE.pattern}|{ALIAS_RE.pattern})$")]
    """`owner/name` (in any case) or the repository's alias."""
    number: Annotated[StrictInt, Field(ge=1, le=NUMBER_MAX)]


class EmptyRequest(Closed):
    pass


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


def _repo(value: str | None) -> str | None:
    """The query `repo`: an `owner/name` in any case, or an alias."""
    return None if value is None else cast(str, _match("repo", value, REPO_RE, ALIAS_RE)).lower()


def _repos(name: str, value: str | None) -> tuple[str, ...]:
    """A list of repositories of the query (`owner/name`, in any case, separated by commas), each once and in lower
    case, at most `every.REPOS_MAX`; empty without the parameter."""
    if value is None:
        return ()
    found = tuple(dict.fromkeys(cast(str, _match(name, one, REPO_RE)).lower() for one in value.split(",")))
    if len(found) > every.REPOS_MAX:
        raise _invalid(name)
    return found


def _limit(value: str | None, maximum: int, name: str = "limit") -> int | None:
    """`limit` of the query (or the parameter `name`), the rows of the answer from 1 to `maximum`, else `400
    request_invalid` at its pointer; None without it: the read's own page."""
    if value is None:
        return None
    if len(value) > len(str(maximum)):  # Python does not convert thousands of digits
        raise _invalid(name)
    try:
        return parse_count(value, maximum, 1, maximum)
    except HubError:
        raise _invalid(name) from None


def _since(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        return parse_time(value)
    except CryptoError:
        raise _invalid("since") from None


async def _read[T](
    context: HubContext,
    principal: Any,
    org: str,
    route: str,
    work: Callable[[Any, UUID, UUID], T],
    *,
    one_state: bool = False,
) -> T:
    """Check the right and run `work` (connection, organization, caller) in one transaction; the time of both goes into
    the histogram. With `one_state` every statement of it reads the same state of the database."""
    user, org_id = cast(UUID, principal.principal_id), path_id(org)

    def run() -> T:
        started = time.perf_counter()
        try:
            with transaction(context.pool) as connection:
                if one_state:
                    connection.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                rights.require(connection, user, rights.ORG_MEMBER, org_id=org_id)
                return work(connection, org_id, user)
        finally:
            READ_SECONDS.observe(route, time.perf_counter() - started)

    return await asyncio.to_thread(run)


async def _member[T](context: HubContext, principal: Any, org: str, work: Callable[[Any, UUID, UUID], T]) -> T:
    """Check the member's right to write and run `work` (connection, organization, caller) in one transaction: the
    writes of the caller's ignore list."""
    user, org_id = cast(UUID, principal.principal_id), path_id(org)

    def run() -> T:
        with transaction(context.pool) as connection:
            rights.require(connection, user, rights.ORG_MEMBER, org_id=org_id, write=True)
            return work(connection, org_id, user)

    return await asyncio.to_thread(run)


def _audit(connection: Any, *, user: UUID, action: str, org: UUID, row: ignores.Ignored, now: datetime) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=action,
            result="ok",
            org_id=org,
            target_kind="pull_ignore",
            target_id=str(row.id),
            detail={},
        ),
    )


@router.get("/v1/orgs/{org}/pulls/summary", auth="browser", right="org:member", read_resource="org.pulls_summary")
async def get_summary(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    show: str | None = None,
    repo: str | None = None,
    sort: str | None = None,
    limit: str | None = None,
    evidence: str | None = None,
) -> dict[str, Any]:
    """The query parameters pick the repositories (`read.Choice`, contracts/changes/LISTS-REPOSITORIES.md) and how much
    the verdict on a red branch names (`evidence`, contracts/changes/ADR-4679.md)."""
    choice = read.Choice(
        show=_choice("show", show, read.SHOWS),
        repo=_repo(repo),
        sort=_choice("sort", sort, read.SORTS),
        limit=_limit(limit, read.ROWS_MAX),
        evidence=_choice("evidence", evidence, read.EVIDENCE) is not None,
    )
    return await _read(
        context,
        principal,
        org,
        "summary",
        lambda connection, org_id, user: read.summary(connection, org_id, user, choice=choice),
        one_state=True,  # the head of a branch and the verdict on it come from two statements
    )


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
    ignored: str | None = None,
    counted_as: str | None = None,
    after: str | None = None,
    limit: str | None = None,
    total: str | None = None,
) -> dict[str, Any]:
    found = read.Filter(
        repo=_repo(repo),
        state=_choice("state", state, STATES) or "open",
        pull_class=_choice("class", pull_class, read.CLASSES),
        mergeable=_choice("mergeable", mergeable, MERGEABLE),
        merge_ready=_flag("merge_ready", merge_ready),
        release=_flag("release", release),
        author=_match("author", author, AUTHOR_RE),
        no_task=_choice("task", task, ("none",)) is not None,
        ignored=_flag("ignored", ignored) is True,
        counted_as=_choice("counted_as", counted_as, read.COUNTED_AS),
        after=_id("after", after),
    )
    # a count of the overview page is one repository's open pull requests, ignored ones too and no release: another
    # word for these would only contradict it
    if counted_as is not None and (repo is None or any(value is not None for value in (state, release, ignored))):
        raise _invalid("counted_as")
    rows, counted = _limit(limit, read.ROWS_MAX), _choice("total", total, ("true",)) is not None
    if counted and rows is None:
        raise _invalid("total")  # a count goes only with a short page (`read.ROWS_MAX`)
    decides = context.config.features.enabled(features.RECORDS_DECIDE)
    return await _read(
        context,
        principal,
        org,
        "pulls",
        lambda connection, org_id, user: read.pulls(
            connection, org_id, user, found, records=decides, limit=rows or read.PULLS_MAX, total=counted
        ),
        one_state=counted,  # the page and its total from one snapshot
    )


@router.get("/v1/orgs/{org}/pulls/changes", auth="browser", right="org:member", read_resource="org.pull_changes")
async def get_changes(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    since: str | None = None,
    after: str | None = None,
    ignored: str | None = None,
) -> dict[str, Any]:
    start, after_id, only = _since(since), _id("after", after), _flag("ignored", ignored) is True
    if start is not None and after_id is not None:
        raise _invalid("after")
    return await _read(
        context,
        principal,
        org,
        "changes",
        lambda connection, org_id, user: read.changes(
            connection, org_id, user, since=start, after=after_id, ignored=only
        ),
    )


@router.get("/v1/orgs/{org}/pulls/ignores", auth="browser", right="org:member", read_resource="org.pull_ignores")
async def get_ignores(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    def work(connection: Any, org_id: UUID, user: UUID) -> dict[str, Any]:
        return {"ignores": ignores.ignores(connection, org_id, user), "max": ignores.IGNORE_MAX}

    return await _read(context, principal, org, "ignores", work)


@router.post("/v1/orgs/{org}/pulls/ignores", auth="browser", right="org:member")
async def post_ignore(body: IgnoreRequest, context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    now = context.clock()

    def work(connection: Any, org_id: UUID, user: UUID) -> ignores.Ignored:
        row = ignores.add(connection, org_id, user, body.repo.lower(), body.number, now=now)
        if row.changed:
            _audit(connection, user=user, action="pull_ignore.add", org=org_id, row=row, now=now)
        return row

    row = await _member(context, principal, org, work)
    return {"id": str(row.id), "pull_id": str(row.pull_id), "added": row.changed}


@router.post("/v1/orgs/{org}/pulls/ignores/{id}/remove", auth="browser", right="org:member")
async def remove_ignore(
    id: str, body: EmptyRequest, context: Context, principal: CurrentPrincipal, org: str
) -> dict[str, Any]:
    now, ignore_id = context.clock(), path_id(id)

    def work(connection: Any, org_id: UUID, user: UUID) -> ignores.Ignored:
        row = ignores.remove(connection, org_id, user, ignore_id, now)
        if row is None:
            raise HubError("not_found")
        _audit(connection, user=user, action="pull_ignore.remove", org=org_id, row=row, now=now)
        return row

    row = await _member(context, principal, org, work)
    return {"id": str(row.id), "pull_id": str(row.pull_id), "removed": True}


class OverviewRequest(Closed):
    """Body of `PUT /v1/orgs/{org}/pull-overview`: the whole ordered list (`agent_hub.pulls.overview.check`)."""

    repos: Annotated[list[StrictStr], Field(max_length=overview.MAX_REPOS)]


AGED = MappingProxyType({"age": features.PULLS_AGE_FILTER})
"""The query `age` of the age filter (ADR-1516 section 11, `agent_hub.pulls.age`): a parameter of the page's reads only
while the feature `pulls_age_filter` is on; off, the pipeline refuses it like any unknown one."""


def _age(value: str | None) -> str | None:
    """`age` of the query as one of `age.AGES` (`agent_hub.pulls.age.check`), else `400 request_invalid` at `/age`."""
    try:
        return pull_age.check(value)
    except ValueError:
        raise _invalid("age") from None


def _person_form(form: str | None, named: bool, forms: tuple[str, ...] = every.FORMS) -> None:
    """The query `form` of a read that takes `person` (`every.FORMS`). Without it the read is of a page from before
    #4386, whose words for a person's pull requests the hub answers no longer: `409 client_outdated`, and never other
    figures under the same filter (ADR-1516 section 13)."""
    if _choice("form", form, forms) is None and named:
        raise HubError("client_outdated")


def _who(person: str | None, form: str | None, wg: UUID | None) -> str | None:
    """The query `person` of the present client (`every.FORM`): a person's ID, `none` or `hidden`
    (`agent_hub.pulls.persons`), over every workgroup the caller reads. None where the read is not of that form: with a
    `wg` a person is one of that workgroup in every form, and the two groups are none of a workgroup."""
    if form != every.FORM or person is None:
        return None
    if person in persons.GROUPS:
        if wg is not None:
            raise _invalid("person")
        return person
    found = _id("person", person)
    return None if wg is not None else str(found)


def _scoped(
    connection: Any, org_id: UUID, user: UUID, *, who: str | None, wg: UUID | None, person: UUID | None
) -> persons.Scope:
    """The scope of a read (`agent_hub.pulls.overview`): `who` of the present client, else the workgroup and person."""
    if who is not None:
        return overview.whose(connection, org_id, user, who)
    return overview.scope(connection, org_id, user, wg, person)


SHOW_COUNTS = ("uncounted",)
"""The query `show` of `open-counts`: which repositories the answer names instead of all of them."""


@router.get(
    "/v1/orgs/{org}/pulls/open-counts",
    auth="browser",
    right="org:member",
    read_resource="org.pull_open_counts",
    query_features=AGED,
)
async def get_open_counts(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    wg: str | None = None,
    person: str | None = None,
    age: str | None = None,
    limit: str | None = None,
    form: str | None = None,
    show: str | None = None,
) -> dict[str, Any]:
    """`show=uncounted` answers only the repositories without a current count (`overview.counts`,
    contracts/changes/PULLS-UNCOUNTED-REPOS.md); any other value is `400 request_invalid` at `/show`."""
    group, older = _id("wg", wg), _age(age)
    who = _who(person, form, group)
    wanted = None if who is not None else _id("person", person)
    _person_form(form, who is not None or wanted is not None)
    size = _limit(limit, overview.MAX_REPOS)
    only = _choice("show", show, SHOW_COUNTS) is not None

    def work(connection: Any, org_id: UUID, user: UUID) -> dict[str, Any]:
        scope = _scoped(connection, org_id, user, who=who, wg=group, person=wanted)
        admin = rights.can(connection, user, rights.ORG_ADMIN, org_id=org_id)
        reader = overview.reader(connection, org_id, user) if scope == shown.WHOLE else None
        return overview.counts(connection, org_id, scope, older, limit=size, names=admin, reader=reader, uncounted=only)

    # one state of the database for every statement: the figures, the rows and the setting are of the same moment
    return await _read(context, principal, org, "open_counts", work, one_state=True)


@router.get(
    "/v1/orgs/{org}/pulls/open-list",
    auth="browser",
    right="org:member",
    read_resource="org.pull_open_list",
    query_features=AGED,
)
async def get_open_list(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    repo: str | None = None,
    after: str | None = None,
    wg: str | None = None,
    person: str | None = None,
    age: str | None = None,
    form: str | None = None,
) -> dict[str, Any]:
    if repo is None or REPO_RE.fullmatch(repo) is None:
        raise _invalid("repo")
    if after is not None and (NUMBER_RE.fullmatch(after) is None or int(after) > NUMBER_MAX):
        raise _invalid("after")
    name, page_after = repo.lower(), None if after is None else int(after)
    group, older = _id("wg", wg), _age(age)
    who = _who(person, form, group)
    wanted = None if who is not None else _id("person", person)
    _person_form(form, who is not None or wanted is not None)

    def work(connection: Any, org_id: UUID, user: UUID) -> dict[str, Any]:
        scope = _scoped(connection, org_id, user, who=who, wg=group, person=wanted)
        return overview.open_list(connection, org_id, user, name, after=page_after, scope=scope, older=older)

    return await _read(context, principal, org, "open_list", work, one_state=True)


@router.get(
    "/v1/orgs/{org}/pulls/open-all",
    auth="browser",
    right="org:member",
    read_resource="org.pull_open_all",
    feature=features.PULLS_ONE_PAGE,
)
async def get_open_all(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    kind: str | None = None,
    repo: str | None = None,
    not_repo: str | None = None,
    state: str | None = None,
    actor: Annotated[str | None, Query(alias="next")] = None,
    wg: str | None = None,
    person: str | None = None,
    age: str | None = None,
    sort: str | None = None,
    after: str | None = None,
    limit: str | None = None,
    form: str | None = None,
) -> dict[str, Any]:
    """Every open pull request of the repositories of the overview setting (`agent_hub.pulls.every`, ADR-1516 section
    10), only while the feature `pulls_one_page` is on: off, the route does not exist. Its `age` is the page's age
    filter at the top (`every.PAGE_AGES`: `24h`, `3d`, `7d`) while the feature `pulls_age_filter` is on, else the list's
    own (`every.AGES`: `day`, `week`, `month`); a value of the other set is `400 request_invalid` at `/age` (ADR-1516
    section 11). `repo` and `not_repo` each name up to `every.REPOS_MAX` repositories, separated by commas
    (contracts/changes/PULLS-OPEN-ROWS.md). `person=none` is not combined with `wg`: a pull request of a
    workgroup has a responsible task. Without `form` the answer has the words of a client from before #4386, and a
    query it does not know or the hub stores no total for is `409 client_outdated` (`every.FORM`, `every.Filter`)."""
    ages = every.PAGE_AGES if context.config.features.enabled(features.PULLS_AGE_FILTER) else every.AGES
    group = _id("wg", wg)
    who = _who(person, form, group)
    no_task = who is None and person == every.NONE
    wanted = None if no_task or who is not None else _id("person", person)
    if no_task and group is not None:
        raise _invalid("person")
    found = every.Filter(
        kind=_choice("kind", kind, every.KINDS) or "feature",
        repos=_repos("repo", repo),
        not_repos=_repos("not_repo", not_repo),
        state=_choice("state", state, every.STATES),
        actor=_choice("next", actor, shown.NEXT),
        no_task=no_task,
        age=_choice("age", age, tuple(ages)),
        sort=_choice("sort", sort, every.SORTS) or "newest",
        after=_id("after", after),
        limit=_limit(limit, every.OPEN_ALL_MAX),
        former=_choice("form", form, every.FORMS) is None,
    )
    _person_form(form, group is not None or wanted is not None)

    def work(connection: Any, org_id: UUID, user: UUID) -> dict[str, Any]:
        scope = _scoped(connection, org_id, user, who=who, wg=group, person=wanted)
        return every.open_all(connection, org_id, user, found, scope)

    return await _read(context, principal, org, "open_all", work, one_state=True)


@router.get(
    "/v1/orgs/{org}/pulls/open-history",
    auth="browser",
    right="org:member",
    read_resource="org.pull_open_history",
    query_features=AGED,
)
async def get_open_history(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    *,
    days: str | None = None,
    wg: str | None = None,
    person: str | None = None,
    age: str | None = None,
    form: str | None = None,
) -> dict[str, Any]:
    window = history.check_days(days)
    if window is None:
        raise _invalid("days")
    # `mine` is the caller, as the responsible-person filter of the page writes it into the address
    mine = person == history.MINE
    group, older = _id("wg", wg), _age(age)
    if _choice("form", form, every.FORMS) == every.FORM:
        # the course of exactly what the page's total counts (`agent_hub.pulls.course`), which knows no workgroup
        if group is not None:
            raise _invalid("wg")
        named = None if mine else _who(person, form, None)

        def counted(connection: Any, org_id: UUID, user: UUID) -> dict[str, Any]:
            return course.course(connection, org_id, user, who=str(user) if mine else named, days=window, older=older)

        return await _read(context, principal, org, "open_history", counted, one_state=True)
    # a page that was open during the deployment: the snapshots, per person and workgroup alone
    who = None if mine else _id("person", person)
    _person_form(form, mine or who is not None)

    def work(connection: Any, org_id: UUID, user: UUID) -> dict[str, Any]:
        scope = overview.scope(connection, org_id, user, group, user if mine else who)
        return history.history(connection, org_id, scope=scope, days=window, older=older)

    return await _read(context, principal, org, "open_history", work, one_state=True)


@router.get("/v1/orgs/{org}/pulls/states", auth="browser", right="org:member", read_resource="org.pull_states")
async def get_states(
    context: Context, principal: CurrentPrincipal, org: str, *, after: str | None = None
) -> dict[str, Any]:
    start, decides = _id("after", after), context.config.features.enabled(features.RECORDS_DECIDE)

    def work(connection: Any, org_id: UUID, user: UUID) -> dict[str, Any]:
        admin = rights.can(connection, user, rights.ORG_ADMIN, org_id=org_id)
        return states.states(connection, org_id, user, after=start, records=decides, names=admin)

    return await _read(context, principal, org, "states", work, one_state=True)


def _overview(connection: Any, config: Any, org_id: UUID) -> dict[str, Any]:
    """The answer of `GET` and `PUT /v1/orgs/{org}/pull-overview`: the setting and the state of the reader's list
    (`list_pending`), read in one statement (`agent_hub.pulls.sync.answer`)."""
    return sync.answer(connection, config, org_id)


@router.get("/v1/orgs/{org}/pull-overview", auth="browser", right="org:member", read_resource="org.pull_overview")
async def get_overview(context: Context, principal: CurrentPrincipal, org: str) -> dict[str, Any]:
    return await _read(
        context,
        principal,
        org,
        "overview",
        lambda connection, org_id, _user: _overview(connection, context.config, org_id),
    )


@router.put("/v1/orgs/{org}/pull-overview", auth="browser", right="org:admin")
async def put_overview(
    body: OverviewRequest, context: Context, principal: CurrentPrincipal, org: str
) -> dict[str, Any]:
    user, org_id, now = cast(UUID, principal.principal_id), path_id(org), context.clock()

    def run() -> tuple[dict[str, Any], bool]:
        with transaction(context.pool) as connection:
            rights.require(connection, user, rights.ORG_ADMIN, org_id=org_id, write=True)
            changed = overview.put(connection, org_id, user, body.repos, now=now)
            return _overview(connection, context.config, org_id), changed

    answer, changed = await asyncio.to_thread(run)
    if changed:
        frames.send([org_id])  # after the commit: the page and the reader's rows of the organization changed
        nextstore.saved(org_id)  # its figures now, not at the next pass; a second frame follows them (E-105)
    return answer


def _owner(value: str) -> str:
    """The owner of the path in lower case; one that can be none is as unknown as any other."""
    if OWNER_RE.fullmatch(value) is None:
        raise HubError("not_found")
    return value.lower()


@router.get("/v1/orgs/{org}/github/{owner}", auth="browser", right="org:member", read_resource="org.github")
async def get_github_owner(
    context: Context, principal: CurrentPrincipal, org: str, owner: str, *, limit: str | None = None
) -> dict[str, Any]:
    found, now, rows = _owner(owner), context.clock(), _limit(limit, overview.MAX_REPOS)
    decides = context.config.features.enabled(features.RECORDS_DECIDE)
    return await _read(
        context,
        principal,
        org,
        "github",
        lambda connection, org_id, user: owner_page.overview(
            connection, org_id, user, found, now=now, records=decides, limit=rows
        ),
        one_state=True,
    )


@router.get(
    "/v1/orgs/{org}/github/{owner}/entries", auth="browser", right="org:member", read_resource="org.github_entries"
)
async def get_github_entries(
    context: Context,
    principal: CurrentPrincipal,
    org: str,
    owner: str,
    *,
    list_name: Annotated[str | None, Query(alias="list")] = None,
    repo: str | None = None,
    branch: str | None = None,
    state: str | None = None,
    after: str | None = None,
) -> dict[str, Any]:
    wanted = owner_page.Filter(
        list=_choice("list", list_name, lists.LISTS),
        repo=None if repo is None else cast(str, _match("repo", repo, NAME_RE)).lower(),
        branch=_choice("branch", branch, lists.BRANCHES) or "develop",
        state=_choice("state", state, (*owner_page.FILTERS, owner_page.SKIPPED)),
        after=int(_match("after", after, POSITION_RE) or 0),
    )
    if wanted.state == owner_page.SKIPPED and (wanted.list == lists.TIMES or wanted.branch != "develop"):
        raise _invalid("state")
    found, now = _owner(owner), context.clock()
    decides = context.config.features.enabled(features.RECORDS_DECIDE)
    return await _read(
        context,
        principal,
        org,
        "github_entries",
        lambda connection, org_id, user: owner_page.entries(
            connection, org_id, user, found, wanted, now=now, records=decides
        ),
        one_state=True,
    )


@router.get(
    "/v1/orgs/{org}/pulls/{owner}/{name}/{number}", auth="browser", right="org:member", read_resource="org.pull"
)
async def get_pull(
    context: Context,
    principal: CurrentPrincipal,
    *,
    org: str,
    owner: str,
    name: str,
    number: str,
    blockers: str | None = None,
) -> dict[str, Any]:
    if not (OWNER_RE.fullmatch(owner) and NAME_RE.fullmatch(name) and NUMBER_RE.fullmatch(number)):
        raise HubError("not_found")
    if int(number) > NUMBER_MAX:
        raise HubError("not_found")
    full_name, wanted = f"{owner}/{name}".lower(), int(number)
    first = _limit(blockers, read.BLOCKERS_MAX, "blockers")
    switches = context.config.features
    decision = switches.enabled(features.PULL_DECISION_READ) and switches.enabled(features.E93_AGENT_DB_AUTHORITY)
    records = switches.enabled(features.PULL_RECORDS)
    decides = switches.enabled(features.RECORDS_DECIDE)
    mirrored = ci.enabled_in(switches)

    def work(connection: Any, org_id: UUID, user: UUID) -> dict[str, Any]:
        found = read.pull(
            connection, org_id, user, full_name, wanted, decision=decision, records=decides, blockers=first
        )
        if mirrored:
            # at exactly the head this read returned (ADR-3794 point 4); None while the mirror cannot say it
            found["displays"] = displays.of_head(
                connection, full_name, str(found["head_sha"]), found["checks"], context.clock()
            )
        if not records:
            return found
        # pull request records, only while the switch is on: the counts and the records at exactly the head this read
        # returned, never a head read again (a push between the two statements)
        head = str(found["head_sha"])
        return found | records_store.pull_extension(connection, org_id, full_name, wanted, head=head)

    return await _read(context, principal, org, "pull", work)


read_route = _read
"""The read of a route of the core pull requests (`_read`) for the record routes of `agent_hub.records.routes`."""
