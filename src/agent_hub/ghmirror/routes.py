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

The reads of a session's GitHub operations (ADR-2032 S9b and S9c, `agent_hub.ghmirror.sessionread`), right `device:wg`:

| Route | Answer |
|---|---|
| `GET /v1/device/github-mirror/{owner}/{name}/pulls/{number}` | the pull request (`sessionread.pull`) |
| `GET /v1/device/github-mirror/{owner}/{name}/issues/{number}/comments` | a page of its comments |
| `GET /v1/device/github-mirror/{owner}/{name}/pulls/{number}/reviews` | a page of its reviews |
| `GET /v1/device/github-mirror/{owner}/{name}/checks` | the checks of a commit (`sessionchecks.checks`) |
| `GET /v1/device/github-mirror/{owner}/{name}/actions/runs` | its newest workflow runs (`sessionchecks.runs`) |

The last two name the commit by `ref` or `number`, exactly one. Each names the reading `session` and `operation`, and
`through` when it asks again after `projecting`, and `right_age`, the seconds since GitHub answered this read to the
operation's identity (`sessionread`, the proof of the right); the lists also `after`, the ID the page starts after. A
malformed owner, name or number names nothing (`404 not_found`), a missing or malformed query is `400 request_invalid`;
without `right_age` the answer is `access`. Each
statement stands alone without a transaction (ADR-1191): the device's view, `sessionread.GATE`, the pull request and,
for a list, its page. Every answer with `kept` false carries its `reason`, and the device reads GitHub as before.

The read of a device's CI controller (ADR-4550, `agent_hub.ghmirror.cireports`), right `device:wg` as well:
`GET /v1/device/github-mirror/{owner}/{name}/ci-reports?head_sha=<sha>` answers what the App reported on the commit, in
two statements: the device's view and `cireports.READ`. It names no session, since the controller works for none, and
it carries no text of GitHub. A controller without an answer waits; it never reads GitHub instead.
`POST` of the same path takes the controller's creations without an answer and a report GitHub refused as a check run as
well and decides on each of them (`cireports.judged`): the device's view, then in one transaction at most five
statements: whether the hub decides for the device on this repository (`cireports.SERVED`; else that is the only one,
and every report is a commit status), three by the primary key of `hub.ci_creation` and `cireports.READ`. Its audit is
the write log's row (`agent_hub.audit.readwait.CI_REPORTS_ROUTE`).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from typing import Annotated, Any, Final, Literal, NamedTuple, cast
from uuid import UUID

from fastapi import Path
from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr

from agent_hub import repo_names
from agent_hub.db.pool import transaction
from agent_hub.device.access import device_view_read
from agent_hub.device.keys import ActiveDevice, device_id
from agent_hub.errors import HubError
from agent_hub.features import GITHUB_OWNER_MAP
from agent_hub.ghmirror import ci, cireports, owners, sessionchecks, sessionlist, sessionread
from agent_hub.http.context import Context, CurrentPrincipal, HubContext
from agent_hub.http.routing import HubRouter
from agent_hub.orgs import rights
from agent_hub.platform.fleet import is_admin
from agent_hub.pulls.routes import NAME_RE, NUMBER_MAX, NUMBER_RE, OWNER_RE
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


AGE_MAX = 2**31 - 1
"""Seconds; the controller's clock may have jumped, and no older creation makes a difference (`cireports.LATE`)."""
RUN_MAX = 2**53 - 1
CheckName = Annotated[StrictStr, Field(pattern=r"^agent/[a-z0-9][a-z0-9_-]{0,39}$")]
Report = Literal["queued", "in_progress", "success", "failure", "cancelled", "neutral"]
"""What a check run of a controller says (`cireports.REPORTS`)."""


class CiCreation(BaseModel):
    """One creation of a check run without an answer (`cireports.Asked`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    id: Annotated[StrictStr, Field(pattern=UUID_PATTERN)]
    name: CheckName
    age: Annotated[StrictInt, Field(ge=0, le=AGE_MAX)]
    attempts: Annotated[StrictInt, Field(ge=1, le=1_000_000)]
    known: Annotated[StrictInt, Field(ge=0, le=RUN_MAX)]
    given_up: StrictBool
    sent: Report | None
    report: Report


class CiRefused(BaseModel):
    """The report GitHub refused as a check run (`cireports.Refused`)."""

    model_config = ConfigDict(extra="forbid", strict=True)
    name: CheckName
    report: Report


class CiReportsRequest(BaseModel):
    """Body of `POST /v1/device/github-mirror/{owner}/{name}/ci-reports`."""

    model_config = ConfigDict(extra="forbid", strict=True)
    head_sha: Annotated[StrictStr, Field(pattern=r"^([0-9a-f]{40}|[0-9a-f]{64})$")]
    age: Annotated[StrictInt, Field(ge=0, le=AGE_MAX)]
    creations: Annotated[list[CiCreation], Field(max_length=cireports.CREATIONS_MAX)]
    refused: CiRefused | None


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


MIRROR = "/v1/device/github-mirror/{owner}/{name}"
UUID_RE = re.compile(UUID_PATTERN)
AFTER_RE = re.compile(r"0|[1-9][0-9]{0,17}")
"""`after`, GitHub's ID of the last object of the page before, 0 for the first page; `through`, a stored delivery;
`right_age`, seconds."""
REF_LENGTH = 200
"""The longest ref of the operations (`contracts/ops/objects.json`, `ref`)."""
type Read = Callable[[Any, sessionread.Asked, sessionread.Anchor], dict[str, Any]]


def _seq(name: str, value: str) -> int:
    if AFTER_RE.fullmatch(value) is None:
        raise HubError("request_invalid", detail={"pointers": [f"/{name}"]})
    return int(value)


def _proof(session: str | None, operation: str | None) -> tuple[UUID, UUID]:
    named = {"session": session, "operation": operation}
    wrong = [f"/{key}" for key, value in named.items() if value is None or UUID_RE.fullmatch(value) is None]
    if wrong:
        raise HubError("request_invalid", detail={"pointers": wrong})
    return UUID(session), UUID(operation)


def _number(number: str) -> int | None:
    found = int(number) if NUMBER_RE.fullmatch(number) else 0
    return found if 0 < found <= NUMBER_MAX else None


def _repo(owner: str, name: str) -> str:
    if not (OWNER_RE.fullmatch(owner) and NAME_RE.fullmatch(name)):
        raise HubError("not_found")
    return repo_names.present(f"{owner}/{name}")


PROOF_AGE: Final = ("right_age",)
"""The seconds since the last proof grow with every call and name no other content, so the read log leaves them out of
the read key; a page, a delivery and an operation stay part of it (ADR-063 section 3, addendum of 2026-12-27)."""


class Query(NamedTuple):
    """The query every read takes: the reading session and operation, the last delivery of an answer `projecting`, and
    the seconds since GitHub answered the read to the operation's identity."""

    session: str | None
    operation: str | None
    through: str | None
    right_age: str | None

    def of(self, repo: str, key: str, value: object = "", *, number: int = 0) -> sessionread.Asked:
        """The question for `key` and `value` of `repo` (`sessionread.target`); `number` is the pull request's, 0 for a
        read of a commit or of the repository."""
        last = None if self.through is None else _seq("through", self.through)
        age = None if self.right_age is None else _seq("right_age", self.right_age)
        proof = _proof(self.session, self.operation)
        return sessionread.Asked(repo, number, *proof, last, sessionread.target(repo, key, value), age)


def _asked(owner: str, name: str, number: str, query: Query) -> sessionread.Asked:
    repo, found = _repo(owner, name), _number(number)
    if found is None:
        raise HubError("not_found")
    return query.of(repo, "number", found, number=found)


async def _behind_the_gate(
    context: HubContext, principal: Any, work: Callable[[Any, sessionread.Asking], dict[str, Any]]
) -> dict[str, Any]:
    """`work` in one worker thread, each statement on its own (autocommit)."""
    device, now, config = device_id(principal), context.clock(), context.config

    def run() -> dict[str, Any]:
        with context.pool.connection() as connection:
            connection.autocommit = True
            try:
                view = device_view_read(connection, device, config.platform_root_key)
                return work(connection, sessionread.Asking(view, device, config.core_repos_org, now))
            finally:
                if not connection.closed:
                    connection.autocommit = False

    return await asyncio.to_thread(run)


async def _session_read(
    context: HubContext, principal: Any, asked: sessionread.Asked, served: sessionread.Read, read: Read
) -> dict[str, Any]:
    """`read` of the pull request behind the gate of `served` (`sessionread.gate`)."""

    def work(connection: Any, asking: sessionread.Asking) -> dict[str, Any]:
        found = sessionread.gate(connection, served, asked, asking)
        if isinstance(found, sessionread.Anchor):
            return read(connection, asked, found)
        return sessionread.refused(found)

    return await _behind_the_gate(context, principal, work)


@router.get(
    MIRROR + "/pulls/{number}",
    auth="device",
    right="device:wg",
    read_resource="device.github_mirror_pull",
    read_cursor=PROOF_AGE,
)
async def get_mirror_pull(
    context: Context,
    principal: ActiveDevice,
    owner: str,
    name: str,
    number: str,
    *,
    session: str | None = None,
    operation: str | None = None,
    through: str | None = None,
    right_age: str | None = None,
) -> dict[str, Any]:
    asked = _asked(owner, name, number, Query(session, operation, through, right_age))
    return await _session_read(context, principal, asked, sessionread.PULL, sessionread.pull)


@router.get(
    MIRROR + "/issues/{number}/comments",
    auth="device",
    right="device:wg",
    read_resource="device.github_mirror_comments",
    read_cursor=PROOF_AGE,
)
async def get_mirror_comments(
    context: Context,
    principal: ActiveDevice,
    owner: str,
    name: str,
    number: str,
    *,
    session: str | None = None,
    operation: str | None = None,
    after: str | None = None,
    through: str | None = None,
    right_age: str | None = None,
) -> dict[str, Any]:
    asked, start = (
        _asked(owner, name, number, Query(session, operation, through, right_age)),
        _seq("after", after or "0"),
    )

    def read(connection: Any, of: sessionread.Asked, anchor: sessionread.Anchor) -> dict[str, Any]:
        return sessionread.comments(connection, of, anchor, start)

    return await _session_read(context, principal, asked, sessionread.PULL_COMMENTS, read)


@router.get(
    MIRROR + "/pulls/{number}/reviews",
    auth="device",
    right="device:wg",
    read_resource="device.github_mirror_reviews",
    read_cursor=PROOF_AGE,
)
async def get_mirror_reviews(
    context: Context,
    principal: ActiveDevice,
    owner: str,
    name: str,
    number: str,
    *,
    session: str | None = None,
    operation: str | None = None,
    after: str | None = None,
    through: str | None = None,
    right_age: str | None = None,
) -> dict[str, Any]:
    asked, start = (
        _asked(owner, name, number, Query(session, operation, through, right_age)),
        _seq("after", after or "0"),
    )

    def read(connection: Any, of: sessionread.Asked, anchor: sessionread.Anchor) -> dict[str, Any]:
        return sessionread.reviews(connection, of, anchor, start)

    return await _session_read(context, principal, asked, sessionread.PULL_REVIEWS, read)


async def _commit_read(
    context: HubContext, principal: Any, of: tuple[str, Query], commit: tuple[str | None, str | None], *, runs: bool
) -> dict[str, Any]:
    """The checks of the commit, or with `runs` its workflow runs; `of` is the repository with the query of every read,
    `commit` its `ref` and `number` as given."""
    (repo, query), (ref, number) = of, commit
    found = None if number is None else _number(number)
    if (ref is None) == (number is None) or (number is not None and found is None):
        raise HubError("request_invalid", detail={"pointers": ["/ref", "/number"]})
    if ref is not None and not 0 < len(ref) <= REF_LENGTH:
        raise HubError("request_invalid", detail={"pointers": ["/ref"]})
    enabled = ci.enabled_in(context.config.features)
    asked = query.of(repo, "ref", ref) if found is None else query.of(repo, "number", found)

    def work(connection: Any, asking: sessionread.Asking) -> dict[str, Any]:
        named = sessionchecks.Commit(found, ref)
        return sessionchecks.answer(connection, asked, named, asking, enabled=enabled, listed=runs)

    return await _behind_the_gate(context, principal, work)


@router.get(
    MIRROR + "/checks",
    auth="device",
    right="device:wg",
    read_resource="device.github_mirror_checks",
    read_cursor=PROOF_AGE,
)
async def get_mirror_checks(
    context: Context,
    principal: ActiveDevice,
    owner: str,
    name: str,
    *,
    session: str | None = None,
    operation: str | None = None,
    through: str | None = None,
    right_age: str | None = None,
    ref: str | None = None,
    number: str | None = None,
) -> dict[str, Any]:
    of = (_repo(owner, name), Query(session, operation, through, right_age))
    return await _commit_read(context, principal, of, (ref, number), runs=False)


@router.get(MIRROR + "/ci-reports", auth="device", right="device:wg", read_resource="device.github_mirror_ci_reports")
async def get_mirror_ci_reports(
    context: Context, principal: ActiveDevice, owner: str, name: str, *, head_sha: str | None = None
) -> dict[str, Any]:
    repo, enabled = _repo(owner, name), ci.enabled_in(context.config.features)
    if head_sha is None or cireports.SHA_RE.fullmatch(head_sha) is None:
        raise HubError("request_invalid", detail={"pointers": ["/head_sha"]})
    sha = head_sha

    def work(connection: Any, asking: sessionread.Asking) -> dict[str, Any]:
        return cireports.answer(connection, repo, sha, _orgs(asking), asking.now, enabled=enabled)

    return await _behind_the_gate(context, principal, work)


def _orgs(asking: sessionread.Asking) -> list[str]:
    return sorted({org for org, _wg in asking.view.assigned()})


@router.post(MIRROR + "/ci-reports", auth="device", right="device:wg")
async def post_mirror_ci_reports(
    body: CiReportsRequest, context: Context, principal: ActiveDevice, owner: str, name: str
) -> dict[str, Any]:
    repo, enabled = _repo(owner, name), ci.enabled_in(context.config.features)
    creations = [
        cireports.Asked(UUID(one.id), one.name, one.age, one.attempts, one.known, one.given_up, one.sent, one.report)
        for one in body.creations
    ]
    if len({one.id for one in creations}) != len(creations):
        raise HubError("request_invalid", detail={"pointers": ["/creations"]})
    refused = None if body.refused is None else cireports.Refused(body.refused.name, body.refused.report)

    def work(connection: Any, asking: sessionread.Asking) -> dict[str, Any]:
        with connection.transaction():
            return cireports.judged(
                connection,
                asking.device,
                (repo, body.head_sha),
                _orgs(asking),
                asking.now,
                age=body.age,
                creations=creations,
                enabled=enabled,
                refused=refused,
            )

    return await _behind_the_gate(context, principal, work)


@router.get(
    MIRROR + "/actions/runs",
    auth="device",
    right="device:wg",
    read_resource="device.github_mirror_runs",
    read_cursor=PROOF_AGE,
)
async def get_mirror_runs(
    context: Context,
    principal: ActiveDevice,
    owner: str,
    name: str,
    *,
    session: str | None = None,
    operation: str | None = None,
    through: str | None = None,
    right_age: str | None = None,
    ref: str | None = None,
    number: str | None = None,
) -> dict[str, Any]:
    of = (_repo(owner, name), Query(session, operation, through, right_age))
    return await _commit_read(context, principal, of, (ref, number), runs=True)


def _page(base: str | None, direction: str | None, page: str | None, per_page: str | None) -> sessionlist.Page:
    found, size = _seq("page", page or "1"), _seq("per_page", per_page or "30")
    wrong = [
        name
        for name, bad in (
            ("/base", base is not None and not 0 < len(base) <= REF_LENGTH),
            ("/direction", direction not in (None, "asc", "desc")),
            ("/page", not 0 < found <= sessionlist.PAGE_MAX),
            ("/per_page", not 0 < size <= sessionlist.PER_PAGE_MAX),
        )
        if bad
    ]
    if wrong:
        raise HubError("request_invalid", detail={"pointers": wrong})
    return sessionlist.Page(base, direction == "asc", found, size)


@router.get(
    MIRROR + "/pulls",
    auth="device",
    right="device:wg",
    read_resource="device.github_mirror_pulls",
    read_cursor=PROOF_AGE,
)
async def get_mirror_pulls(
    context: Context,
    principal: ActiveDevice,
    owner: str,
    name: str,
    *,
    session: str | None = None,
    operation: str | None = None,
    through: str | None = None,
    right_age: str | None = None,
    base: str | None = None,
    direction: str | None = None,
    page: str | None = None,
    per_page: str | None = None,
) -> dict[str, Any]:
    asked = Query(session, operation, through, right_age).of(_repo(owner, name), "repository")
    wanted = _page(base, direction, page, per_page)

    def work(connection: Any, asking: sessionread.Asking) -> dict[str, Any]:
        return sessionlist.answer(connection, asked, wanted, asking)

    return await _behind_the_gate(context, principal, work)
