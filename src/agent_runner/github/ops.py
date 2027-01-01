"""Shared parts of the GitHub executors and pre-checks (05-runner.md section 12.1, 03-api.md section 9, ADR-015).

- `client_of(context, body, label)`: the client of an opened body; its rate gate is the GitHub account's
  (`quota_owner`, HOT-52), so every record of one account shares one quota.
- `actor_client(context, operation)`: a client with the token of the **task owner**'s own primary record while it is
  released to the workgroup (`credentials.acting`, KONZEPT E-72, ADR-636; the only place that decides it and opens the
  credential; HOT-14, ADR-070) - decrypted from the credential cache only for the duration of the block.
- `identity_body(context, operation, data)` / `identity_client(context, operation, data)`: the body of, and a client
  with the token of, the GitHub identity a pre-check resolved for the task (`identity.Resolved.data()` in the pre-check
  data, KOR-47, ADR-078), opened through `credentials.acting` as well: the task owner's primary record (its record ID
  must still be the resolved one: a primary record changed in between is not used), any other record by its ID
  (`acting.opened_identity`; a personal record only of the task owner, released). `data_client` takes the resolved
  identity when the data names one, else the task owner's primary record (`actor_client`).
- No task owner, no release, no cached or fetchable record, a record that does not open or a body without a usable
  token is `NotConnected`; a hub that cannot be asked for a missing record is `GitHubError("unreachable")` (retryable).
- `executor(body)`: a `403` that refuses access (SAML single sign-on, an organisation's restriction, a right the token
  lacks) is `repo_not_accessible` with the one next step in its message (`reach`, KOR-65); everything else is
- `failure(error, not_found=...)`: the operation failure of a `GitHubError`: `401` -> `github_not_connected`, `404`
  -> the type's code, `410` (the repository's issues are disabled, KOR-25) -> `not_found` with `ISSUES_DISABLED`,
  retryable errors (network, `5xx`, `429`, secondary and primary rate limits) -> `upstream_error` with `retryable`
  and `retry_after`, a `403` that names an organisation requiring SSO authorisation of the token -> `upstream_error`
  with `SSO_REQUIRED` (GitHub's authorisation URL is never passed on), a write the client refused for a vendor or
  model name of AI (`client.TextRefused`, ADR-657) -> `params_invalid` with the place and the fix, a write the client
  refused because it would take a pull request out of draft without the Ready rule (`client.ReadyRefused`, ADR-1298)
  -> `rights_denied` with `ready_rule=ready_not_permitted` (the executor also writes `ready_refused`, a log line),
  anything else -> `upstream_error` with `refused_text`: the request that failed (`GitHubError.call`), GitHub's HTTP
  status, the error's kind and GitHub's own message, secrets masked (`ci.tail.masked`), printable ASCII, at most 1024
  characters (the production incident of 2026-12-22: a bare "GitHub refused the request." named neither the call nor
  the status); the executor writes the same facts as the log line `github_refused`.
- validators of the GitHub answer fields a result carries (`contracts/ops/objects.json`): an answer that does not fit
  the result contract is `upstream_error`, never passed on.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import PurePath
from typing import Any

from agent_runner.ci.tail import masked
from agent_runner.credentials import acting, identities
from agent_runner.credentials.cache import CredentialUnavailable, RecordRefused
from agent_runner.github import app, gitobj, quota, reach
from agent_runner.github.client import (
    TOKEN_RE,
    GitHubClient,
    GitHubError,
    GitHubResponse,
    HubMismatchRefused,
    ReadyRefused,
    TextRefused,
    settings_for,
)
from agent_runner.operations.extensions import CheckFailed, OperationContext, OperationFailed
from agent_runner.operations.records import Operation
from agent_runner.orgs.db import session
from agent_runner.sync.http import HubRefusal, HubTransportError

URL_RE = re.compile(r"^https://[!-~]{1,2048}$")
SHA_RE = gitobj.OID_RE
"""A full object ID of a SHA-1 or a SHA-256 repository (`gitobj.OID_RE`, `contracts/ops/objects.json#/$defs/sha`)."""
LOGIN_RE = re.compile(r"^[A-Za-z0-9-]{1,39}(\[bot\])?$")
REPO_RE = re.compile(r"^[A-Za-z0-9-]{1,39}/[A-Za-z0-9._-]{1,100}$")
TIME_RE = re.compile(
    r"^[0-9]{4}-(0[1-9]|1[0-2])-(0[1-9]|[12][0-9]|3[01])T([01][0-9]|2[0-3]):[0-5][0-9]:[0-5][0-9](\.[0-9]{1,6})?Z$"
)
MAX_GITHUB_ID = 9_007_199_254_740_991
MAX_NUMBER = 2_147_483_647
NOT_CONNECTED = (
    "The task owner's GitHub connection is missing or was refused; the task owner must connect GitHub again (and"
    " release it to this workgroup)."
)
ISSUES_DISABLED = "Issues are disabled in this repository."
SSO_REQUIRED = (
    "The organisation of the repository requires SSO authorisation of the GitHub token; the owner of the "
    "task's GitHub identity must authorise the token for the organisation at GitHub."
)


class NotConnected(Exception):
    """The task owner has no usable (released) GitHub credential on this device."""


class NotReleased(NotConnected):
    """The task owner's own GitHub record exists but is not released to the operation's workgroup (ADR-636)."""


class OwnerLeft(NotConnected):
    """The task owner's own GitHub record exists but the owner no longer writes in the operation's workgroup
    (ADR-636)."""


def quota_owner(body: Mapping[str, Any], label: str) -> str:
    """Whose rate gate a client uses (HOT-52): GitHub counts requests per account, so every record of one GitHub
    account (`user_id`, the account ID the identity check of ADR-078 section 4 confirmed) shares one gate - a person's
    own record and company records of the same account alike; a record without one keeps the gate of its owner."""
    account = body.get("user_id")
    if isinstance(account, int) and not isinstance(account, bool):
        return f"account:{account}"
    return label


@asynccontextmanager
async def client_of(
    context: Any, body: Mapping[str, Any], label: str, operation: Any = None
) -> AsyncIterator[GitHubClient]:
    """A client with the token of an opened body (`NotConnected` without a usable token); a body in the App form
    yields `app_client` for the operation's scope (`app.scope_of`)."""
    found = app.app_of(body)
    if found is not None:
        async with app_client(context, found, app.scope_of(operation)) as made:
            yield made
        return
    token = body.get("token")
    if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
        raise NotConnected
    client = settings_for(context).client(token, quota_owner(body, label))
    source = body.get("source")
    client.source = source if isinstance(source, str) else "device_flow"  # the kind of connection (`reach`, KOR-65)
    account = body.get("user_id")
    client.account = account if isinstance(account, int) and not isinstance(account, bool) else None
    login = body.get("login")
    client.login = login if isinstance(login, str) and LOGIN_RE.fullmatch(login) else None
    del token
    async with client:
        yield client


@asynccontextmanager
async def jwt_client(context: Any, found: app.App) -> AsyncIterator[GitHubClient]:
    """A client with the App JWT of a record (`app.jwt_of`; `NotConnected` when its key is unusable); it counts against
    the App's own gate (`app:<app_id>`)."""
    settings = settings_for(context)
    try:
        jwt = app.jwt_of(found, settings.wall())
    except app.AppKeyInvalid:
        raise NotConnected from None
    settings.apps[found.app_id] = found  # its webhook events are read and reported (`budgets.read_apps`, ADR-1051)
    async with settings.client(jwt, quota.app_gate(found.app_id)) as client:
        yield client


@asynccontextmanager
async def app_client(context: Any, found: app.App, scope: app.Scope) -> AsyncIterator[GitHubClient]:
    """A client with an installation token of the App for the scope (`app.AppTokens.grant`, ADR-681 section 2): the
    rate gate of its installation (`installation:<id>`, HOT-52), `source` `app`. It reads with the read token of the
    scope's repository (`app.AppTokens.reader`, one permission set and one key of kept answers for every operation type
    of the repository) and writes with the scope's own token. A `401` drops both tokens, so the next client mints new
    ones; `app.NotInstalled` when the App is not installed on the scope's repository.

    A `404` that leaves the block for the scope's repository itself (`GitHubError.missing`) contradicts the token GitHub
    minted for it: both tokens and the kept installation are dropped and GitHub is asked for the installation
    (`app.AppTokens.located`). Only its own `404` there is `app.NotInstalled`; an installation it names makes the `404`
    a failure of the moment (`app.contradicted`), and a redirect or a failed read is passed on."""
    settings = settings_for(context)
    tokens = app.tokens_for(settings)
    async with jwt_client(context, found) as signer:
        grant = await tokens.grant(signer, found, scope, settings.wall())
        reader = await tokens.reader(signer, found, scope, settings.wall())
    # its kept answers are the installation's, repository's and permission set's, not the hourly token's (ADR-809)
    # the read token is of the same installation: its requests count on this client's gate (`installation:<id>`) and
    # in the shared budget the hub merges for it (ADR-1051)
    client = settings.client(grant.token, quota.installation_gate(grant.installation_id), cache_key=grant.cache_key)
    if reader is not None and reader.cache_key is not None:
        client.read_with(reader.token, reader.cache_key)
    client.source, client.company_app, client.bot_id = app.SOURCE, found.slug, found.user_id
    client.app_permissions, client.app_lacking = dict(grant.permissions), grant.lacking
    async with client:
        try:
            yield client
        except GitHubError as error:
            unseen = scope.repo is not None and (error.missing or "").lower() == scope.repo.lower()
            if error.kind == "unauthorized" or unseen:
                tokens.drop(grant.token)
                if reader is not None:
                    tokens.drop(reader.token)
            if scope.repo is None or not unseen:
                raise
            tokens.forget(found, grant.installation_id, scope.repo)
            async with jwt_client(context, found) as signer:
                await tokens.located(signer, found, scope.repo, settings.wall())
            raise app.contradicted(error) from None


@asynccontextmanager
async def write_client(context: Any, found: app.App, op_type: str, repo: str) -> AsyncIterator[GitHubClient]:
    """A client for one write of the App that reads nothing at GitHub (rule E-93): the installation is the one the
    record names for the owner of `repo`, and the token asks for exactly what the type writes with (`app.wanted`), for
    this repository alone; GitHub refuses the token where the installation grants less. `app.NotInstalled` when the
    record names no installation for the owner, or GitHub knows it no more or not for this repository."""
    settings = settings_for(context)
    owner, name = repo.split("/", 1)
    number = found.installation_of(owner)
    if number is None:
        raise app.NotInstalled(repo, found.slug)
    try:
        jwt = app.jwt_of(found, settings.wall())
    except app.AppKeyInvalid:
        raise NotConnected from None
    async with settings.client(jwt, quota.app_gate(found.app_id)) as signer:
        try:
            token, _until = await app.mint(signer, number, repositories=[name], permissions=app.wanted(op_type))
        except GitHubError as error:
            if app.refusal(error) == app.REFUSED_REPOSITORY:
                raise app.NotInstalled(repo, found.slug) from None
            raise
    client = settings.client(token, quota.installation_gate(number))
    client.source, client.company_app, client.bot_id = app.SOURCE, found.slug, found.user_id
    async with client:
        yield client


async def app_installation_lists(
    context: Any, operation: Any, data: Mapping[str, Any], path: str, key: str
) -> list[list[Any]]:
    """The paginated list `path` (its array under `key`) read with a read token of every installation of the resolved
    identity's App (`app.AppTokens.every`, ADR-681): one list per installation. `NotConnected` when the identity is no
    App or its key is unusable."""
    async with identity_body(context, operation, data) as body:
        found = app.app_of(body) if data.get("identity_kind") == "org" else None
        if found is None:
            raise NotConnected
        settings = settings_for(context)
        tokens = app.tokens_for(settings)
        lists: list[list[Any]] = []
        async with jwt_client(context, found) as signer:
            for number in await tokens.every(signer, found):
                grant = await tokens.grant(signer, found, app.Scope(None, None), settings.wall(), installation=number)
                gate = quota.installation_gate(number)
                async with settings.client(grant.token, gate, cache_key=grant.cache_key) as client:
                    lists.append(await client.items(path, key=key))
    return lists


READ_PULLS, READ_CONTENTS = "github.read_pulls", "github.read_contents"
READ_REFS = "github.read_refs"
"""The types of the background readers (`app.WANTED`), each exactly what its path reads: the outcomes (`GET
/pulls/{n}`: pull requests; the moved-target check read it too until the hub took that check over, ADR-1316 P9b,
`agent_hub.movedtarget`),
the central conflict watch of a linked pull request the hub's reader does not cover
(`github.watch`, ADR-608) (`GET /pulls/{n}` and a git ref: pull requests and contents), and an upstream's tip (a git
ref: contents). No operation of these types exists, only clients opened for them (`on_repo`; `github.` opens the GitHub
credential)."""


class OnRepo:
    """An operation (or a stand-in of a background read) scoped to one repository: `params` names only `repo`, `type`
    is the operation's unless given; every other attribute is the operation's (`on_repo`)."""

    def __init__(self, operation: Any, repo: str, op_type: str | None = None) -> None:
        self._operation = operation
        self.params = {"repo": repo}
        self.type = op_type if op_type is not None else getattr(operation, "type", None)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._operation, name)


def on_repo(operation: Any, repo: str, op_type: str | None = None) -> Any:
    """`operation` scoped to `repo` (`OnRepo`): a client opened for it holds a company account's App token for exactly
    that repository (`app.scope_of`, ADR-681 section 2) - for reads of another repository than the operation's, and for
    background reads of several repositories, one client per repository."""
    return OnRepo(operation, repo, op_type)


@asynccontextmanager
async def widened_client(
    context: Any, operation: Any, data: Mapping[str, Any], *names: str
) -> AsyncIterator[GitHubClient]:
    """The client of `data_client` with the App token's scope widened by `write` permissions (`app.widened`, ADR-681
    section 2): a company account's App opens a token that holds them for the block (for a ref move that changes
    `.github/workflows/`, `push.workflows_between`); any other connection opens as `data_client`."""
    with app.widened(*names):
        async with data_client(context, operation, data) as client:
            yield client


@asynccontextmanager
async def actor_client(context: Any, operation: Operation) -> AsyncIterator[GitHubClient]:
    try:
        async with (
            acting.opened(context, operation, "github") as body,
            client_of(context, body, str(acting.identity_user(operation)), operation) as client,
        ):
            yield client
    except CredentialUnavailable as unavailable:
        if unavailable.reason == acting.NOT_RELEASED_REASON:
            raise NotReleased from None
        if unavailable.reason == acting.OWNER_LEFT_REASON:
            raise OwnerLeft from None
        raise NotConnected from None
    except HubRefusal:
        raise NotConnected from None
    except HubTransportError:
        raise GitHubError("unreachable", retryable=True) from None


@asynccontextmanager
async def _body(context: Any, operation: Operation, data: Mapping[str, Any]) -> AsyncIterator[dict[str, Any]]:
    identity_id, owner = str(data["github_identity"]), str(data["identity_owner"])
    if data.get("identity_primary"):
        async with acting.opened(context, operation, "github") as body:
            async with session(context.pool) as conn:
                current = await acting.primary_record_id(conn, operation)
            if (current, acting.identity_user(operation)) != (identity_id, owner):
                raise NotConnected
            yield body
        return
    found = await identities.meta(context, identity_id)
    if found is None or found.owner != owner:
        raise NotConnected
    async with acting.opened_identity(context, operation, found) as body:
        yield body


@asynccontextmanager
async def identity_body(context: Any, operation: Operation, data: Mapping[str, Any]) -> AsyncIterator[dict[str, Any]]:
    """The decrypted body of the resolved identity (module docstring)."""
    try:
        async with _body(context, operation, data) as body:
            yield body
    except (CredentialUnavailable, HubRefusal, RecordRefused):
        raise NotConnected from None
    except HubTransportError:
        raise GitHubError("unreachable", retryable=True) from None


@asynccontextmanager
async def identity_client(context: Any, operation: Operation, data: Mapping[str, Any]) -> AsyncIterator[GitHubClient]:
    """A client with the token of the resolved identity (module docstring)."""
    label = str(data["identity_owner"])
    async with identity_body(context, operation, data) as body, client_of(context, body, label, operation) as client:
        yield client


def data_client(
    context: Any, operation: Operation, data: Mapping[str, Any]
) -> AbstractAsyncContextManager[GitHubClient]:
    """The resolved identity's client when the pre-check data names one, else the task owner's primary record."""
    return identity_client(context, operation, data) if "github_identity" in data else actor_client(context, operation)


def failure(error: GitHubError, *, not_found: str = "not_found") -> OperationFailed:
    if isinstance(error, TextRefused):  # refused before it was sent (ADR-657): the session corrects its text
        return OperationFailed("params_invalid", message=error.refusal)
    if isinstance(error, ReadyRefused):  # refused before it was sent (ADR-1298): no Ready without the Ready rule
        return OperationFailed("rights_denied", message=error.refusal)
    if isinstance(error, HubMismatchRefused):  # refused before it was sent (ADR-1778): the device's hubs disagree
        return OperationFailed("rights_denied", message=error.refusal)
    return _github_failure(error, not_found=not_found)


def _github_failure(error: GitHubError, *, not_found: str) -> OperationFailed:
    if error.kind == "unauthorized":
        return OperationFailed("github_not_connected", message=NOT_CONNECTED)
    if error.kind == "not_found":
        return OperationFailed(not_found)
    if error.kind == "gone":
        return OperationFailed("not_found", message=ISSUES_DISABLED)
    if error.sso:
        return OperationFailed("upstream_error", message=SSO_REQUIRED)
    if error.retryable:
        return OperationFailed("upstream_error", retryable=True, retry_after=error.retry_after)
    return OperationFailed("upstream_error", message=refused_text(error))


REFUSED = "GitHub refused the request"
REFUSED_MAX = 1024
"""The longest message of an operation error (`contracts/ops/objects.json#/$defs/error`)."""


def _printable(text: str) -> str:
    return "".join(char if " " <= char <= "~" else "?" for char in text)


def refused_text(error: GitHubError) -> str:
    """The message of a GitHub refusal that no other rule names (module docstring): `GitHub refused the request: POST
    /repos/{r}/issues/*/labels answered HTTP 403 (forbidden): <GitHub's message>.`"""
    call = _printable(error.call) if error.call else "a request"
    status = f"HTTP {error.status}" if error.status is not None else "no HTTP status"
    said = " ".join(_printable(masked(error.message)).split())
    text = f"{REFUSED}: {call} answered {status} ({error.kind})" + (f": {said}" if said else "")
    return printable_cut(text if text.endswith(".") else text + ".")


def printable_cut(text: str) -> str:
    """`text` as the contract allows a message: printable ASCII, at most `REFUSED_MAX` characters (cut with `...`)."""
    text = _printable(text)
    return text if len(text) <= REFUSED_MAX else text[: REFUSED_MAX - 3] + "..."


def refused_line(ctx: OperationContext, error: GitHubError) -> str:
    """The runner's log line of a refusal that ends as `refused_text`: the operation, its type, the call, the status,
    the kind and the place it was raised; GitHub's message only in the operation's failure."""
    status = "none" if error.status is None else str(error.status)
    call = _printable(error.call).replace(" ", "_") if error.call else "none"
    op_type = getattr(ctx.operation, "type", None) or "none"
    return (
        f"runner.github github_refused operation_id={ctx.operation.id} type={op_type} call={call}"
        f" status={status} kind={error.kind} at={raised_at(error)}\n"
    )


def raised_at(error: BaseException) -> str:
    """Where `error` was raised, `<module>.<function>:<line>` of its innermost frame (`none` without a traceback): an
    answer the runner itself takes as invalid names no request, so this is the only trace of the check that refused."""
    found = error.__traceback__
    if found is None:
        return "none"
    while found.tb_next is not None:
        found = found.tb_next
    code = found.tb_frame.f_code
    return f"{PurePath(code.co_filename).stem}.{code.co_name}:{found.tb_lineno}"


def precheck_refused(op_id: object, op_type: str, code: str, error: GitHubError) -> str:
    """The runner's log line of a pre-check GitHub's answer ended: the operation, its type, the code of the refusal, the
    request, GitHub's HTTP status, the kind and the place it was raised; never GitHub's message."""
    status = "none" if error.status is None else str(error.status)
    call = _printable(error.call).replace(" ", "_") if error.call else "none"
    return (
        f"precheck_refused operation_id={op_id} type={op_type} code={code} call={call} status={status}"
        f" kind={error.kind} at={raised_at(error)}"
    )


Body = Callable[[OperationContext, GitHubClient], Awaitable[dict[str, Any]]]


def executor(body: Body, *, not_found: str = "not_found") -> Callable[[OperationContext], Awaitable[dict[str, Any]]]:
    """An executor that runs `body` with the resolved identity's client and maps the GitHub failures."""

    async def run(ctx: OperationContext) -> dict[str, Any]:
        client: GitHubClient | None = None
        try:
            async with data_client(ctx.context, ctx.operation, ctx.data) as client:
                return await body(ctx, client)
        except NotConnected:
            raise OperationFailed("github_not_connected", message=NOT_CONNECTED) from None
        except app.NotInstalled as missing:
            raise OperationFailed("repo_not_accessible", message=not_installed(ctx.context, missing).message) from None
        except GitHubError as error:
            if isinstance(error, ReadyRefused):
                ready_refused(ctx, "ready_not_permitted")
            if isinstance(error, HubMismatchRefused):  # no access hint: the device itself is misconfigured (ADR-1778)
                raise failure(error) from None
            refused = _refused(client, ctx, error)
            if refused is not None:
                try:
                    raise refused from None
                finally:  # no cycle with its traceback (`GitHubClient._ask`)
                    del refused
            failed = failure(error, not_found=not_found)
            if failed.message is not None and failed.message.startswith(REFUSED + ":"):
                ctx.context.log.write(refused_line(ctx, error))
            try:
                raise failed from None
            finally:
                del failed

    return run


def ready_refused(ctx: OperationContext, code: str) -> None:
    """The runner's log line of a Ready the executor refused (ADR-1298): the hub's `operation.failed` keeps only the
    error code `rights_denied`, this line names the pull request and the code of the Ready rule."""
    number = ctx.params.get("number")
    ctx.context.log.write(f"runner.github ready_refused operation_id={ctx.operation.id} pr={number} code={code}\n")


def not_installed(context: Any, missing: app.NotInstalled) -> CheckFailed:
    """`repo_not_accessible` with the next step "install the App on the repository" (`reach.install_step`, ADR-681
    section 2) for a repository the company account's App is not installed on; a pre-check raises it (the pipeline
    holds the operation until the App reaches the repository), an executor ends with its message."""
    step = reach.install_step(settings_for(context).web_url, missing.slug, missing.repo)
    return CheckFailed("repo_not_accessible", message=reach.message(step, missing.repo), next_step=step)


def _refused(client: GitHubClient | None, ctx: OperationContext, error: GitHubError) -> OperationFailed | None:
    """`repo_not_accessible` with the one next step for a `403` access refusal at execution time (`reach`, KOR-65);
    a permission a company account's App token lacks is `upstream_error` with its own sentence
    (`reach.permission_refusal`), and a repository GitHub redirects is `repo_not_accessible` with the request to use its
    current name (`reach.renamed`)."""
    refused = reach.renamed(error) or reach.forbidden(client, ctx.params.get("repo"), error)
    return None if refused is None else OperationFailed(refused.code, message=refused.message)


def invalid() -> GitHubError:
    return GitHubError("invalid_response")


def text(value: object, pattern: re.Pattern[str]) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        raise invalid()
    return value


def integer(value: object, maximum: int = MAX_GITHUB_ID) -> int:
    if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= maximum:
        raise invalid()
    return value


def repo_id(repository: object) -> int | None:
    """GitHub's immutable ID of a repository object of an answer (`id`), None where the answer names none: a name can
    change, the ID never (`contexts.store.pull_of_branch`)."""
    found = repository.get("id") if isinstance(repository, dict) else None
    if not isinstance(found, int) or isinstance(found, bool) or not 1 <= found <= MAX_GITHUB_ID:
        return None
    return found


KEPT_ID = "id_kept"
"""The mark `confirmed` sets on a repository answer whose `id` the response cache gave without asking GitHub."""


def confirmed(answer: GitHubResponse) -> dict[str, Any]:
    """A repository answer (`GET /repos/{r}`), marked `KEPT_ID` where the response cache gave its `id` without asking
    GitHub (`GitHubResponse.kept`): the repository may have been deleted and made anew under its name since, with
    another ID (Review 2 of #4439). A write keeps such an ID as `head_repo_id` with `head_repo_id_kept`: it excludes
    only a pull request of another ID whose head names no repository, else the names decide (Review 2 of #4454,
    `contexts.store.pull_of_branch`); no further request is sent for it."""
    found = obj(answer.data)
    return {**found, KEPT_ID: True} if answer.kept and repo_id(found) is not None else found


def kept_id(repository: object) -> bool:
    """`repository` is an answer whose `id` came from the response cache (`confirmed`)."""
    return isinstance(repository, Mapping) and repository.get(KEPT_ID) is True


def obj(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise invalid()
    return value


def flag(value: object) -> bool:
    if not isinstance(value, bool):
        raise invalid()
    return value
