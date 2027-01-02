"""GitHub HTTP client of the runner (05-runner.md section 12.1 "Rate limits" and headers, ADR-015).

REST only, never the `git` binary; the one exception is `graphql` (HOT-30: GitHub changes a pull request's draft
state only through GraphQL), which posts to GitHub's GraphQL endpoint with the same headers, and `upload_pack` (HOT-58:
Git's smart HTTP protocol, still without the `git` binary; with `receive_pack` for a push). Every API request
carries `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28` and, with a token,
`Authorization: Bearer <token>`; the timeout is 30 s; redirects
are never followed, except by `download` (tarballs, RUN-10), which follows exactly one redirect to the codeload host of
the configured web URL - or, for a job log (ADR-552), to the `https` storage URL GitHub names (`log_allowed`) - and
never forwards the token there.

Answers are classified into `GitHubError` with a closed `kind`:

| Answer | `kind` | retryable |
|---|---|---|
| connection error, timeout | `unreachable` (`cause`: the transport error's class, e.g. `ReadError`) | yes |
| `5xx` | `server_error` | yes |
| `429`; `403` with `Retry-After` or the secondary-limit message | `rate_limited` (`Retry-After`, else 60 s) | yes |
| `403`/`429` with `x-ratelimit-remaining: 0` (primary limit, see below) | `rate_limited` (seconds to the reset) | yes |
| `401` | `unauthorized` (token revoked or unknown) | no |
| other `403` | `forbidden` (`sso` when `x-github-sso: required...`: an organisation requires SSO authorisation) | no |
| `404`, `409`, `410`, `422` | `not_found`, `conflict`, `gone` (e.g. issues disabled), `unprocessable` | no |
| `3xx`, any other status, a body that is not JSON or larger than the limit | `invalid_response` | no |

A refusal for the primary limit whose reset is at most 60 s away is waited for once and the request repeated. A
successful answer with `x-ratelimit-remaining: 0` closes the rate gate of the account for that resource (`core`,
`graphql`, ...) until the reset: the next request of that resource waits for it when it is at most 60 s away and fails
`rate_limited` (retryable, `retry_after`) otherwise (05 section 12.1: "wait until reset (<= 60 s else retryable
failure)"); a request of the write lane is sent once instead and only GitHub's own refusal holds it (ADR-1051).
Every `rate_limited` failure writes the time until which the quota is used up into the running step's note
(`quota.noted`): the pipeline holds the operation until then instead of failing it (HOT-52). Retries are the
pipeline's (RUN-07, 03-api.md section 9); the client itself repeats a request only after a primary-limit wait.

HOT-52: every answer updates the account's budget of its resource (`quota.Budget`: limit, remaining, reset), every
request is counted by the daemon's meter (`quota.Meter`), and `GET` answers are kept in the daemon's response cache
(`quota.ResponseCache`): an object named by its SHA is never asked again, anything else with an `ETag` is asked again
with `If-None-Match`, whose `304` GitHub does not count.

ADR-798: before every request (also a tarball's download) the budget scheduler admits it by its lane
(`quota.Budget.hold`: writes always, background work and reads above their floors - the hub's shared view across the
daemons of the identity, else 40 % and 15 % of the budget (ADR-1051) - and reads, below 50 % while the budget is
behind its window, within their session's fair part), else it fails `rate_limited` until the reset (the fair share
until the budget is on pace, a floor of the hub until its view runs out, the daemon's own floor at most
`quota.OWN_FLOOR_RECHECK_S`, `quota.Budget.recheck`), noted for the step
and counted as a hold of its lane. A daemon's clients (`GitHubSettings.client`) give a kept answer of the repository
or of a commit's checks again without asking while it is fresh (`quota.fresh_for`; every write to the repository ends
that), and a `GET` that is already on its way for the same token and URL is joined instead of sent again
(`quota.Flights`).

ADR-1052: a client of a GitHub App reads (`GET`, `graphql_read`, `download`) with the read token of its installation and
repository (`read_with`) and keeps its answers under that token's key; writes, GraphQL mutations and Git fetches go
with its own token. A query with REST as its fallback (`graphql_try`) never waits for the `graphql` budget and leaves
the running step's note as it was when it fails; such a refusal counts no hold of its lane (ADR-1051 section 5: its
caller reads with REST at once, nobody waits).

ADR-1298: a write that would take a pull request out of draft or open one (the GraphQL mutation
`markPullRequestReadyForReview`, any GraphQL write whose query text names `createPullRequest`, a REST create without
`draft: true`, a REST update with `draft` other than `true`; `ready_shapes`) is refused before it is sent
(`ReadyRefused`) - since WP-29b no session's operation takes a pull request out of draft (the hub writes Ready,
ADR-1939) -, except for a person's own act on the central executor (`ready_shapes.person_ready`, ADR-3726) and, for the
REST create of a release pull request of the CI controller only, under its sealed release permit
(`ready_shapes.release_create`). A GraphQL create is never permitted: the platform opens pull requests over REST.

`GitHubSettings` (one per daemon, `settings_for(context)`) carries the configured URLs, the client IDs (GitHub App,
OAuth App), the GitHub App's URL name, the clocks, the rate gates per account, the meter and the response cache; tests
may set `github_options` (`GitHubOptions`) on the context.
"""

from __future__ import annotations

import asyncio
import base64
import inspect
import json
import math
import re
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit

import httpx

from agent_runner import bulkio, hub_binding
from agent_runner.github import gitobj, objects, quota, ready_shapes, rights, vendor_names
from agent_runner.httpshare import AsyncClient, tls_context

TOKEN_RE = re.compile(r"^[!-~]{1,4096}$")
"""A GitHub token as stored and sent: printable ASCII without spaces, at most 4096 characters."""

ACCEPT = "application/vnd.github+json"
API_VERSION = "2022-11-28"
USER_AGENT = "agent-runner"
GIT_USER_AGENT = "git/agent-runner"
"""The user agent of the Git requests (`_git`): GitHub speaks protocol version 2 with Git clients."""
TIMEOUT_S = 30.0
UPLOAD_PACK_TIMEOUT_S = 300.0
GIT_PIECE_BYTES = 256 * 1024
"""The largest piece of the body of a Git request that is sent at once."""
MAX_REFUSAL_BYTES = 64 * 1024
"""How much of a refused Git fetch's body is read for its classification (`upload_pack`)."""
MAX_BODY_BYTES = 16 * 1024 * 1024
"""Upper bound of a JSON answer (pages of at most 100 items; pull-request patches are bounded by GitHub)."""
LARGE_ANSWER_BYTES = 1024 * 1024
"""A kept answer of an object named by its SHA of at least this many bytes - the size of one piece of the pool's file
work (`bulkio.PIECE_BYTES`) - is parsed in the `bulkio` pool (`request`): the recursive tree listing of a whole
repository (about 9 MB for 36 000 entries). Ordinary answers of a few KiB are parsed in place, without the pool."""
PACK_INLINE_BYTES = 64 * 1024
"""An answer of fewer bytes is compressed for the cache in place (under 1 ms), a larger one in the `bulkio` pool."""
RATE_WAIT_MAX_S = 60.0
DEFAULT_RETRY_AFTER_S = quota.DEFAULT_WAIT_S
RETRY_AFTER_MAX_S = 3600.0
PER_PAGE = 100
SECONDARY_TEXT = "secondary rate limit"
KINDS = frozenset(
    {
        "unreachable",
        "server_error",
        "rate_limited",
        "unauthorized",
        "forbidden",
        "not_found",
        "conflict",
        "gone",
        "unprocessable",
        "invalid_response",
    }
)
REDIRECTS = frozenset({301, 302, 303, 307, 308})
MOVED = frozenset({301, 307, 308})
"""How GitHub answers an API request that names a repository by a former name (`GitHubError.moved`)."""
MOVING = frozenset({"issues", "branches", "commits"})
"""What moves inside a repository that keeps its name: GitHub redirects a transferred issue and a renamed branch too, so
a redirect of a request for one of them, or for a commit a branch may name, says nothing about the repository
(`moved_repo`)."""
_STATUS_KINDS = {401: "unauthorized", 404: "not_found", 409: "conflict", 410: "gone", 422: "unprocessable"}
_LINK_NEXT_RE = re.compile(r'<([^>]+)>\s*;\s*rel="next"')
_SSO_URL_RE = re.compile(r"url=(\S+)")
_SSO_PATH_RE = re.compile(r"^/orgs/[A-Za-z0-9-]{1,39}/sso$")
_SSO_QUERY_RE = re.compile(r"^authorization_request=[A-Za-z0-9_.~-]{1,512}$")
TOKEN_KINDS = (
    ("ghu_", "github_app"),
    ("gho_", "oauth_app"),
    ("ghp_", "classic"),
    ("github_pat_", "fine_grained"),
)
"""Prefixes of GitHub's token formats and the kind of token they mark (KOR-65); anything else is `unknown`."""


def token_kind(token: str | None) -> str:
    """`github_app` (a GitHub App user token), `oauth_app` (an OAuth App token, also the GitHub CLI's), `classic`,
    `fine_grained` (personal access tokens) or `unknown`, from the token's prefix."""
    for prefix, kind in TOKEN_KINDS:
        if token is not None and token.startswith(prefix):
            return kind
    return "unknown"


def sso_link(web_url: str, header: str) -> str | None:
    """The authorisation URL of an `x-github-sso: required; url=...` header when it is
    `<web origin>/orgs/<org>/sso?authorization_request=<id>` on the configured web host, else None."""
    match = _SSO_URL_RE.search(header)
    if match is None:
        return None
    web, target = urlsplit(web_url), urlsplit(match.group(1))
    if (target.scheme, target.netloc) != (web.scheme, web.netloc) or target.fragment:
        return None
    if not _SSO_PATH_RE.fullmatch(target.path) or not _SSO_QUERY_RE.fullmatch(target.query):
        return None
    return match.group(1)


class GitHubError(Exception):
    """A refused or failed GitHub request: closed `kind`, HTTP `status`, whether a retry may succeed, `retry_after`
    seconds, GitHub's `message` (kept for classification; passed on only in the refusal of a merge,
    `merge.refusal_text`) and, of `unreachable`, the `cause`:
    the class name of the transport error (`ConnectError`, `ReadError`, `RemoteProtocolError`, ...; it names the
    phase - connecting, sending, reading - and carries no secret) and, of `forbidden`, `sso`: GitHub named an
    organisation that requires SSO authorisation of the token (header `x-github-sso: required; url=...`) and
    `sso_url`: that URL when it is exactly GitHub's authorisation page of an organisation on the configured web host
    (`sso_link`; KOR-65: the one next step shown to the person, never anything else of the header). `call` names the
    request that failed as the meter names it (`quota.endpoint_of`: `POST /repos/{r}/issues/*/labels`, never a name),
    set by `GitHubClient.request` and `items`; `ops.refused_text` names it in the failure of an operation. `moved` is
    the repository (`owner/name`) the failed request named when GitHub answered it with a redirect (`MOVED`): it was
    renamed or transferred, and the client follows no redirect (`reach.renamed`). It stays None for a request that names
    one issue, branch or commit, which may have moved by itself (`moved_repo`). `missing` is the repository a read of
    the repository itself named when GitHub answered it `404` (`missing_repo`): the token does not see it."""

    def __init__(
        self,
        kind: str,
        *,
        status: int | None = None,
        retryable: bool = False,
        retry_after: float | None = None,
        message: str = "",
        cause: str = "",
        sso: bool = False,
        sso_url: str | None = None,
        call: str = "",
    ) -> None:
        if kind not in KINDS:
            raise ValueError(f"unknown GitHub error kind: {kind!r}")
        super().__init__(kind)
        self.kind = kind
        self.status = status
        self.retryable = retryable
        self.retry_after = retry_after
        self.message = message
        self.cause = cause
        self.sso = sso
        self.sso_url = sso_url
        self.call = call
        self.moved: str | None = None
        self.missing: str | None = None


def missing_repo(relative: str) -> str | None:
    """The repository (`owner/name`) a `404` of the read `/repos/{owner}/{name}` or of its list of pull requests says
    the token does not see; None for any other request, whose `404` is a missing part of the repository."""
    parts = relative.strip("/").split("/")[1:]
    return "/".join(parts[:2]) if parts[2:] in ([], ["pulls"]) else None


def moved_repo(relative: str) -> str | None:
    """The repository (`owner/name`) a redirect of the request `/repos/{owner}/{name}...` says was renamed; None when
    the request names one issue, branch or commit (`MOVING`): that one may have moved, not the repository."""
    parts = relative.strip("/").split("/")[1:]
    named = parts[2:]
    return None if len(named) > 1 and named[0] in MOVING else "/".join(parts[:2])


class TextRefused(GitHubError):
    """A write request whose text names a vendor or model of AI, carries a generated-with footer or a co-author
    trailer of AI (`vendor_names.outgoing`, ADR-657): refused before it is sent, kind `unprocessable`, never
    retryable. `field` is the body field, `refusal` the sentence that names the place and the fix; `ops.failure` makes
    it `params_invalid` with that sentence."""

    def __init__(self, field: str, refusal: str) -> None:
        super().__init__("unprocessable", message=refusal)
        self.field = field
        self.refusal = refusal


class ReadyRefused(GitHubError):
    """A write request that would take a pull request out of draft without a permit of the Ready rule
    (`ready_shapes.refusal`, ADR-1298): refused before it is sent, kind `unprocessable`, never retryable. `refusal` is
    the sentence (`ready_rule=ready_not_permitted: ...`); `ops.failure` makes it `rights_denied` with it."""

    def __init__(self, refusal: str) -> None:
        super().__init__("unprocessable", message=refusal)
        self.refusal = refusal


class HubMismatchRefused(GitHubError):
    """A request of a device whose identity and configuration name hubs of different environments
    (`agent_runner.hub_binding`, ADR-1778): refused before it is sent, kind `forbidden`, never retryable; `ops.failure`
    makes it `rights_denied` with `refusal`."""

    def __init__(self, refusal: str) -> None:
        super().__init__("forbidden", message=refusal)
        self.refusal = refusal


async def _bound(_request: httpx.Request) -> None:
    """The request hook of every client (ADR-1778): nothing leaves a misconfigured device (`hub_binding.check`) - an
    API call, a redirect target, a download or a Git fetch."""
    try:
        hub_binding.check()
    except hub_binding.HubMismatch as refused:
        raise HubMismatchRefused(str(refused)) from None


def refused_here(error: GitHubError) -> bool:
    """Whether the client itself refused the request before it was sent (`TextRefused`, `ReadyRefused`,
    `HubMismatchRefused`): a handler that reads GitHub's `unprocessable` or `conflict` as an answer of GitHub (an
    existing branch, a lease) raises such a refusal on instead, so it reaches the session with its own code and
    sentence (`ops.failure`)."""
    return isinstance(error, TextRefused | ReadyRefused | HubMismatchRefused)


WRITE_METHODS = frozenset({"POST", "PATCH", "PUT", "DELETE"})


def outgoing(
    method: str,
    path: str,
    url: str | None,
    body: Mapping[str, object] | None,
    params: Mapping[str, str | int] | None = None,
    *,
    reads: bool = False,
) -> None:
    """The refusals of a write request before it is sent: a text that breaks the rule of ADR-657 (`TextRefused`), then
    a request that would take a pull request out of draft or open one without a permit of the Ready rule
    (`ReadyRefused`, ADR-1298): its path and body (`ready_shapes.refusal`), a write to a GraphQL path with a mutation
    off the allowlist of the mutations the runner sends (`ready_shapes.mutation_refusal`; `reads` a query of
    `graphql_read`; a REST body that merely contains the word `mutation` goes out), and its query
    string - the one of `path` or `url` and the `params` - in every decoded reading (`ready_shapes.query_refusal`, the
    same check `web.request` runs). An absolute `url` is GraphQL's endpoint (`graphql`): judged by the path of that
    URL."""
    parts = urlsplit(path if url is None else url)
    refused = vendor_names.outgoing(method, parts.path, body)
    if refused is not None:
        raise TextRefused(*refused)
    query = "&".join(item for item in (parts.query, urlencode(dict(params or {}))) if item)
    ready = (
        ready_shapes.refusal(method, parts.path, body)
        or ready_shapes.mutation_refusal(method, parts.path, body, reads=reads)
        or ready_shapes.query_refusal(method, parts.path, query)
    )
    if ready is not None:
        raise ReadyRefused(ready)


@dataclass(frozen=True)
class GitHubResponse:
    status: int
    data: Any
    headers: httpx.Headers
    kept: bool = False
    """The answer came from the response cache while it was fresh (`GitHubClient._fresh`), and GitHub was not asked:
    nothing of this request confirms it (a repository deleted and made anew under its name since names another ID,
    `access.repository`). An answer GitHub gave, confirmed with `304` or another request joined on its way is not."""


@dataclass(frozen=True)
class _Ask:
    """One request as `GitHubClient.request` prepared it for `GitHubClient._ask`: the cache key of a `GET` with a
    token, whether its answer never changes, the kept answer, and the repository with its write generation at the
    start (an answer stored later carries that generation, so a write in between makes it stale)."""

    method: str
    target: str
    body: Mapping[str, object] | None
    params: Mapping[str, str | int] | None
    resource: str
    endpoint: str
    key: tuple[str, str] | None
    fixed: bool
    cached: quota.Cached | None
    repo: str | None
    generation: int
    reads: bool = False
    """A `POST` that only reads (a GraphQL query, `GitHubClient.graphql_read`): admitted in the lane of a read."""
    scope: str | None = None
    touched: tuple[int, int] = (0, 0)
    """What of the repository the read is (`quota.scope_of`) and its event generation at the start (ADR-798 A1): an
    event of GitHub's webhooks in between makes the stored answer stale as a write does."""


_NO_WAIT: ContextVar[bool] = ContextVar("github_no_wait", default=False)
"""A query with a REST fallback runs (`GitHubClient.graphql_try`): no request of it waits for a used-up budget."""


def graphql_failure(items: list[dict[str, Any]], status: int | None = None) -> GitHubError:
    """The failure of a GraphQL answer with `errors` (`GitHubClient.graphql`): an error of type `NOT_FOUND` is
    `not_found`, `FORBIDDEN` `forbidden`, any other `unprocessable`; GitHub's messages kept for classification only."""
    kinds = {item.get("type") for item in items}
    kind = "not_found" if "NOT_FOUND" in kinds else "forbidden" if "FORBIDDEN" in kinds else "unprocessable"
    message = "; ".join(str(item["message"]) for item in items if isinstance(item.get("message"), str))
    return GitHubError(kind, status=status, message=message)


def _held() -> bool:
    """Whether a refused request counts as a hold of its lane (`quota.Budget.waited`, the hub's held-step alarm,
    ADR-1051 section 5): not while a query with a REST fallback runs (`_NO_WAIT`) - it fails at once and its caller
    reads with REST now, so nobody waits for it."""
    return not _NO_WAIT.get()


class _NoteKept:
    """The context of `note_kept`: it never swallows an exception."""

    def __init__(self) -> None:
        self.note: Any = None
        self.kept: tuple[Any, Any] | None = None

    def __enter__(self) -> None:
        self.note = quota.NOTE.get()
        self.kept = None if self.note is None else (self.note.seconds, self.note.transient)

    def __exit__(self, kind: type[BaseException] | None, _error: BaseException | None, _trace: object) -> None:
        if kind is not None and issubclass(kind, GitHubError) and self.note is not None and self.kept is not None:
            self.note.seconds, self.note.transient = self.kept


def note_kept() -> _NoteKept:
    """A request whose failure another request replaces (`GitHubClient.graphql_try`, `pull_text._named`): its
    `GitHubError` leaves the running step's note (`quota.Note`) as it was - the wait for a reset or the transient
    failure belongs to a request the replacement makes unnecessary, so it never makes the step wait or count as
    transient; the replacement's own failure notes its own."""
    return _NoteKept()


@dataclass
class RateGate:
    """The budgets of one account per resource (`quota.Budget`; `blocked_until`: the wall-clock time until which its
    `core` quota is used up)."""

    budgets: dict[str, quota.Budget] = field(default_factory=dict)

    def budget(self, resource: str) -> quota.Budget:
        return self.budgets.setdefault(resource, quota.Budget())

    @property
    def blocked_until(self) -> float:
        return self.budget("core").blocked_until

    @blocked_until.setter
    def blocked_until(self, value: float) -> None:
        self.budget("core").blocked_until = value


def resource_of(target: str) -> str:
    """The quota a request counts against: GraphQL its own, search its own, everything else `core`."""
    path = urlsplit(target).path
    if path.endswith("/graphql"):
        return "graphql"
    return "search" if "/search/" in path else "core"


@dataclass
class GitHubOptions:
    """Test injection: clocks of the client (wall clock for rate-limit resets, sleep) and the HTTP transport."""

    wall: Callable[[], float] = time.time
    sleep: Callable[[float], Awaitable[None]] | None = None
    transport: httpx.AsyncBaseTransport | None = None
    fresh: bool = True
    """False: the daemon's clients ask GitHub for every read again (tests of what GitHub answers in between)."""


@dataclass
class GitHubSettings:
    api_url: str
    web_url: str
    client_id: str | None
    wall: Callable[[], float]
    sleep: Callable[[float], Awaitable[None]]
    transport: httpx.AsyncBaseTransport | None = None
    gates: dict[str, RateGate] = field(default_factory=dict)
    oauth_client_id: str | None = None
    """The public client ID of the OAuth App whose device flow `github.connect` prefers (KOR-65); None: not set up."""
    app_slug: str | None = None
    """The URL name of the GitHub App (`<web>/apps/<slug>`), for the install link of a next step (KOR-65)."""
    meter: quota.Meter = field(default_factory=quota.Meter)
    cache: quota.ResponseCache = field(default_factory=quota.ResponseCache)
    flights: quota.Flights = field(default_factory=quota.Flights)
    fresh: bool = True
    """Fresh answers for the daemon's clients (`quota.fresh_for`, ADR-798); tests switch them off with
    `GitHubOptions.fresh`."""
    apps: dict[int, Any] = field(default_factory=dict)
    """The App records (`app_form.App`) the daemon opened a JWT client for, by App ID (`ops.jwt_client`): whose
    webhook events it reads and reports (`budgets.read_apps`, ADR-1051 section 5)."""

    def gate(self, owner: str) -> RateGate:
        return self.gates.setdefault(owner, RateGate())

    def sample(self) -> quota.Sample:
        """The quota's sample for the monitoring textfile (`quota.sample`)."""
        return quota.sample(self.meter, {owner: gate.budgets for owner, gate in self.gates.items()})

    def client(self, token: str | None, owner: str | None = None, *, cache_key: str | None = None) -> GitHubClient:
        """A client for one use (close it with `aclose` or `async with`); `owner` names the account whose quota it
        uses (`ops.client_of`: the GitHub account of the identity); `cache_key` the key of its kept answers when it is
        not the token's digest (`quota.installation_key` of an App's installation token, ADR-809)."""
        made = GitHubClient(
            cache_key=cache_key,
            api_url=self.api_url,
            web_url=self.web_url,
            token=token,
            wall=self.wall,
            sleep=self.sleep,
            gate=self.gate(owner) if owner is not None else RateGate(),
            transport=self.transport,
            meter=self.meter,
            cache=self.cache,
            flights=self.flights,
            fresh=self.fresh,
        )
        made.oauth_client_id, made.app_slug = self.oauth_client_id, self.app_slug
        return made


ATTRIBUTE = "github_settings"


def settings_for(context: Any) -> GitHubSettings:
    """The GitHub settings of this daemon (built on first use from `context.config`)."""
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, GitHubSettings):
        return found
    options = getattr(context, "github_options", None)
    options = options if isinstance(options, GitHubOptions) else GitHubOptions()
    config = context.config
    built = GitHubSettings(
        api_url=str(config.github_api_url).rstrip("/"),
        web_url=str(config.github_web_url).rstrip("/"),
        client_id=config.github_client_id,
        wall=options.wall,
        sleep=options.sleep or context.host.sleep,
        transport=options.transport,
        oauth_client_id=getattr(config, "github_oauth_client_id", None),
        app_slug=getattr(config, "github_app_slug", None),
        fresh=options.fresh,
    )
    setattr(context, ATTRIBUTE, built)
    return built


def _header_number(headers: httpx.Headers, name: str) -> int | None:
    value = headers.get(name, "")
    return int(value) if value.isascii() and value.isdigit() else None


def _message(data: object) -> str:
    """GitHub's `message` and, of a `422`, the `message` and `field:<name>` of each `errors` item, joined by `; `."""
    if not isinstance(data, dict):
        return ""
    parts = [data.get("message")]
    errors = data.get("errors")
    for item in errors if isinstance(errors, list) else []:
        if isinstance(item, dict):
            parts.append(item.get("message"))
            field = item.get("field")
            parts.append(f"field:{field}" if isinstance(field, str) else None)
    return "; ".join(part for part in parts if isinstance(part, str))


def _parse(raw: bytes) -> object:
    if not raw:
        return None
    try:
        return json.loads(raw)
    except (ValueError, RecursionError):
        raise GitHubError("invalid_response") from None


def graphql_url(api_url: str) -> str:
    """GitHub's GraphQL endpoint of an API URL: `<api>/graphql` (github.com, the double), and `<host>/api/graphql`
    for the API URL `<host>/api/v3` of a GitHub Enterprise Server."""
    base = api_url.rstrip("/")
    return base.removesuffix("/v3") + "/graphql" if base.endswith("/api/v3") else base + "/graphql"


def codeload_allowed(web_url: str, location: str) -> bool:
    """A tarball redirect target on the codeload host of the configured web URL: `https://codeload.<host>/...`, or
    the double's `<web origin>/codeload/...` (the double serves codeload under its own origin)."""
    web, target = urlsplit(web_url), urlsplit(location)
    if target.username is not None or target.password is not None or not target.netloc:
        return False
    if target.scheme == "https" and target.netloc == f"codeload.{web.netloc}":
        return True
    return (target.scheme, target.netloc) == (web.scheme, web.netloc) and target.path.startswith("/codeload/")


def log_allowed(_web_url: str, location: str) -> bool:
    """A job log redirect target (ADR-552): GitHub sends the plain text log from a storage host of its own with a
    signed, short-lived URL, so any `https` URL with a host and without credentials; the token never goes there."""
    target = urlsplit(location)
    return target.scheme == "https" and bool(target.hostname) and target.username is None and target.password is None


class GitHubClient:
    """One token's requests to the GitHub API (and the web host for the device flow)."""

    def __init__(
        self,
        *,
        api_url: str,
        web_url: str,
        token: str | None,
        wall: Callable[[], float],
        sleep: Callable[[float], Awaitable[None]],
        gate: RateGate,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = TIMEOUT_S,
        meter: quota.Meter | None = None,
        cache: quota.ResponseCache | None = None,
        flights: quota.Flights | None = None,
        fresh: bool = False,
        cache_key: str | None = None,
    ) -> None:
        self.api_url = api_url.rstrip("/")
        self.web_url = web_url.rstrip("/")
        self._token = token
        # the token's digest, or the key all tokens of one App installation share (`quota.installation_key`)
        self._token_key = cache_key if cache_key is not None and token is not None else quota.token_key(token)
        self._read_token: str | None = None
        """The token of the reads (`read_with`; an App's read token of the repository), None: the token itself."""
        self.meter = meter if meter is not None else quota.Meter()
        self.cache = cache if cache is not None else quota.ResponseCache()
        self.flights = flights if flights is not None else quota.Flights()
        self.fresh = fresh
        """Whether kept answers are given again without asking GitHub while fresh (`quota.fresh_for`); a daemon's
        clients do (`GitHubSettings.fresh`), a client made on its own does not."""
        self.token_kind = token_kind(token)
        """The kind of the token (`token_kind`), kept after `aclose` for the next step of a refusal (KOR-65)."""
        self.source: str | None = None
        """How the connection was made (`device_flow`, `token`; credential body), set by `ops.actor_client`."""
        self.account: int | None = None
        """The GitHub account ID of the token (the credential body's `user_id`, confirmed by the identity check of
        ADR-078 section 4), set by `ops.client_of`; None when the body names none."""
        self.login: str | None = None
        """The login of that account (the credential body's `login`), set by `ops.client_of`; None when the body names
        none. `ready_target` names both to the hub as the account the operation acts as (WP-29b, ADR-1939)."""
        self.oauth_client_id: str | None = None
        self.app_slug: str | None = None
        """The OAuth App's client ID and the GitHub App's URL name of the settings (`GitHubSettings.client`), for the
        next step of an access refusal (`reach`)."""
        self.company_app: str | None = None
        """The URL name of the company account's GitHub App whose installation token the client carries (ADR-681,
        `ops.app_client`), for the next step of an access refusal (`reach.install_step`); None for any other token."""
        self.bot_id: int | None = None
        """The account ID of that App's bot user (the record's `user_id`), which the client acts as: an installation
        token cannot read `GET /user` (`a38.poster_id`); None for any other token."""
        self.app_permissions: dict[str, str] = {}
        """The permissions that App's installation token holds (`app.Grant.permissions`: the scope's narrowed to what
        the installation grants), so a caller sees a widening the installation does not grant
        (`push.workflows_between`); empty for any other token."""
        self.app_lacking: tuple[str, ...] = ()
        """What that token lacks of what its operation asked for (`app.Grant.lacking`, `name: level`), so a `403
        Resource not accessible by integration` names it (`reach.permission_refusal`); empty for any other token."""
        self.wall = wall
        self.sleep = sleep
        self.gate = gate
        self._client = AsyncClient(
            transport=transport,
            follow_redirects=False,
            timeout=timeout,
            trust_env=False,
            verify=tls_context(trust_env=False),  # one per process, not one per client (HOT-63)
            event_hooks={"request": [_bound]},  # ADR-1778: nothing leaves a device configured for another hub
        )

    @property
    def cache_key(self) -> str:
        """The digest that stands for the token of the client's reads in the caches (`quota.token_key`; for an App's
        installation token `quota.installation_key`, of its read token once `read_with` named one), never the
        token."""
        return self._token_key

    def read_with(self, token: str, cache_key: str) -> None:
        """Read with `token` from now on (`app.AppTokens.reader`, ADR-809 as amended): every `GET`, GraphQL query
        (`graphql_read`) and download goes with it and keeps its answers under `cache_key`; every write, a GraphQL
        mutation and a Git fetch go with the client's own token. Only a client with a token reads with another one."""
        if self._token is not None:
            self._read_token, self._token_key = token, cache_key

    async def kept(self, path: str, params: Mapping[str, str | int]) -> bytes | None:
        """The kept answer of a `GET` of an object named by its SHA (`quota.immutable`; `path` below the API URL), as
        GitHub sent it (not parsed), without a request and without counting one; None when this client keeps none."""
        key, fixed = self._cache_key("GET", self.api_url + path, params)
        found = self.cache.get(key) if key is not None and fixed else None
        if found is None or found.etag is not None:
            return None
        if found.length < LARGE_ANSWER_BYTES:
            return found.body
        return await bulkio.run(lambda: found.body)

    def holds(self, path: str, params: Mapping[str, str | int]) -> bool:
        """Whether this client keeps that answer (`kept`), without unpacking it."""
        key, fixed = self._cache_key("GET", self.api_url + path, params)
        found = self.cache.get(key) if key is not None and fixed else None
        return found is not None and found.etag is None

    async def keep(self, path: str, params: Mapping[str, str | int], raw: bytes) -> None:
        """Keep `raw` as the answer of a `GET` of an object named by its SHA (`quota.immutable`; `path` below the API
        URL), which never changes: `request` gives it to this client's later reads without a request (`cached`)."""
        key, fixed = self._cache_key("GET", self.api_url + path, params)
        if key is not None and fixed:
            self.cache.put(key, await _packed(quota.Cached(200, raw, (), None, at=self.wall())))

    def saw_commit(self, repo: str, sha: object) -> None:
        """Remember a commit of `repo` that an answer other than a REST answer of GitHub names (`_saw`): the state the
        hub keeps of a pull request, a GraphQL answer."""
        if isinstance(sha, str) and gitobj.OID_RE.fullmatch(sha) is not None:
            self.cache.saw_commit(repo, sha)

    def knows_commit(self, repo: str, sha: str) -> bool:
        """Whether GitHub named the full SHA `sha` as a commit of `repo` to this daemon before
        (`quota.ResponseCache.commits`)."""
        return self.cache.knows_commit(repo, sha)

    async def aclose(self) -> None:
        self._token = self._read_token = None
        await self._client.aclose()

    async def __aenter__(self) -> GitHubClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    def _headers(self, *, read: bool = False) -> dict[str, str]:
        """The headers of a request; `read`: a read, which goes with the read token where the client has one."""
        headers = {"Accept": ACCEPT, "X-GitHub-Api-Version": API_VERSION, "User-Agent": USER_AGENT}
        token = self._read_token if read and self._read_token is not None else self._token
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def low(self, resource: str = "core") -> bool:
        """The account's budget of `resource` is below the reserve or used up (`quota.Budget.low`)."""
        return self.gate.budget(resource).low(self.wall())

    def _limited(self, wait: float, *, status: int | None = None) -> GitHubError:
        """A retryable `rate_limited` failure, noted for the running step (`quota.noted`)."""
        quota.noted(wait)
        return GitHubError("rate_limited", status=status, retryable=True, retry_after=wait)

    async def _gate_wait(self, resource: str = "core", lane: str = "read") -> None:
        """Wait for a closed rate gate of `resource` (at most `RATE_WAIT_MAX_S`, else `rate_limited`). A write is sent
        at once instead (ADR-1051 section 3): the gate is this daemon's last word, GitHub's 0 may have passed or been
        seen late, and GitHub itself refuses a write it does not take - so a write is tried once, never held here. A
        query with a REST fallback (`graphql_try`) fails at once and counts no hold (`_held`): nobody waits for it."""
        budget = self.gate.budget(resource)
        wait = budget.blocked_until - self.wall()
        if wait <= 0 or lane == "write":
            return
        if wait > RATE_WAIT_MAX_S or _NO_WAIT.get():  # a query with a REST fallback goes to REST at once
            if _held():
                budget.waited(lane, wait)
            raise self._limited(wait)
        await self.sleep(wait)

    def _note_limit(self, headers: httpx.Headers, resource: str = "core") -> float | None:
        """Update the budget of the answer's resource by GitHub's word, as far as it keeps it (`quota.Budget.note`: a
        word of another live window only when it shows more used); close its gate on `x-ratelimit-remaining: 0`,
        whichever window says it. The seconds until the reset (None when not exhausted)."""
        named = headers.get("x-ratelimit-resource", "")
        budget = self.gate.budget(named if named in quota.RESOURCES else resource)
        limit, remaining = (
            _header_number(headers, "x-ratelimit-limit"),
            _header_number(headers, "x-ratelimit-remaining"),
        )
        reset = _header_number(headers, "x-ratelimit-reset")
        if limit is not None and remaining is not None:
            budget.note(limit, remaining, None if reset is None else float(reset), self.wall())
        if remaining != 0:
            return None
        until = float(reset) if reset is not None else self.wall() + DEFAULT_RETRY_AFTER_S
        budget.blocked_until = max(budget.blocked_until, until)
        return max(until - self.wall(), 0.0)

    def _cache_key(
        self, method: str, target: str, params: Mapping[str, str | int] | None
    ) -> tuple[tuple[str, str] | None, bool]:
        """The response cache's key of a `GET` with a token (None otherwise) and whether its answer never changes."""
        if method != "GET" or self._token is None:
            return None, False
        query = urlencode(sorted((name, str(value)) for name, value in (params or {}).items()))
        address = f"{target}?{query}" if query else target
        # the query of the path (the A38 guard names `?ref=<sha>` in it) and the parameters together
        named = parse_qsl(urlsplit(target).query, keep_blank_values=True)
        query_of = dict(named)
        fixed = len(query_of) == len(named) and not set(query_of) & set(params or {})
        fixed = fixed and quota.immutable(method, self._relative(target), {**query_of, **(params or {})})
        return (self._token_key, address), fixed

    def _relative(self, target: str) -> str:
        """The path of `target` below the API URL's base path (an Enterprise Server's `/api/v3`)."""
        path = urlsplit(target).path
        base = urlsplit(self.api_url).path.rstrip("/")
        return path.removeprefix(base) if base and path.startswith(base) else path

    def _endpoint(self, method: str, target: str) -> str:
        return quota.endpoint_of(method, self._relative(target))

    def count(self, resource: str, endpoint: str, outcome: str) -> None:
        """One request in the daemon's meter (the monitoring textfile) and in the budget of `resource` (`resource_of`)
        of this client's identity for the report to the hub (`quota.Budget.tally`, ADR-1914)."""
        self.meter.count(endpoint, outcome)
        self.gate.budget(resource).tally(endpoint, outcome)

    def _admit(self, resource: str, method: str) -> str:
        """The budget scheduler's admission (`quota.Budget.hold`): a request its lane may not send now fails
        `rate_limited` for the scheduler's wait (until the reset, or below a floor of the hub until its view runs out,
        or below the daemon's own floor at most `quota.OWN_FLOOR_RECHECK_S`, `quota.Budget.recheck`), noted for the
        running step (the pipeline holds or waits it; the conflict watch skips) and counted as a hold of its lane
        (`quota.Budget.waited`; not for a query with a REST fallback, `_held`).
        The lane of the admitted request."""
        kind, session = quota.CALLER.get()
        lane = quota.lane_of(method, kind)
        budget = self.gate.budget(resource)
        wait = budget.hold(lane, session, self.wall())
        if wait is not None:
            if _held():
                budget.waited(lane, wait)
            raise self._limited(wait)
        return lane

    async def whole(
        self, method: str, target: str, *, body: Mapping[str, object] | None, accept: str | None, limit: int
    ) -> tuple[int, httpx.Headers, bytes]:
        """One request exactly as asked and GitHub's answer whatever its status, for the general request of an agent
        with full access (`general_request`, ADR-5867): never from the cache, never repeated, no redirect followed, and
        no answer raised as a refusal. `target` is the path with its query. The answer's body holds more than `limit`
        bytes when GitHub's was longer, and ends there. The caller judges the request with `outgoing` first.
        `GitHubError` only where GitHub gave no answer or the budget of the account admits no read."""
        path = target.partition("?")[0]
        resource, endpoint = resource_of(self.api_url + path), self._endpoint(method, self.api_url + path)
        repo, write = quota.repo_of(path), method in WRITE_METHODS
        lane = self._admit(resource, "GET" if not write else method)
        await self._gate_wait(resource, lane)
        headers = {**self._headers(), **({} if accept is None else {"Accept": accept})}
        content = None
        if body is not None:
            content = json.dumps(body, separators=(",", ":")).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = self._client.build_request(method, self.api_url + target, headers=headers, content=content)
        if write:
            self.cache.written(repo, path)
            quota.wrote()
        try:
            status, answered, raw = await self._send(request, limit, cut=True)
        finally:
            if write:  # as `request`: a read begun meanwhile is stale as well
                self.cache.written(repo, path)
        self._note_limit(answered, resource)
        self.count(resource, endpoint, "counted")
        self.gate.budget(resource).spend(*quota.CALLER.get(), lane=lane)
        return status, answered, raw

    async def _send(
        self, request: httpx.Request, limit: int, *, cut: bool = False
    ) -> tuple[int, httpx.Headers, bytes]:
        """The answer of one request; a body above `limit` is `invalid_response`, or ends there with `cut` (then it is
        longer than `limit`)."""
        try:
            response = await self._client.send(request, stream=True)
            try:
                chunks: list[bytes] = []
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > limit and not cut:
                        raise GitHubError("invalid_response", status=response.status_code)
                    chunks.append(chunk)
                    if size > limit:
                        break
            finally:
                await response.aclose()
        except httpx.HTTPError as error:
            quota.unavailable()
            raise GitHubError("unreachable", retryable=True, cause=type(error).__name__) from None
        if response.status_code != 304:  # GitHub counts it: by the owner's hook (ADR-2032 S0; not F11)
            self._owned(quota.owner_of(self._relative(str(request.url)), request.content))
        return response.status_code, response.headers, b"".join(chunks)

    def _owned(self, owner: str | None) -> None:
        """One answered request of `owner`'s repository in the meter by whether its webhooks are live
        (`quota.Meter.owners`, ADR-2032 S0): `_send`, `download` and `upload_pack`."""
        self.meter.owned(self.cache.hooked(owner, self.wall()))

    def _refusal(self, status: int, headers: httpx.Headers, data: object, exhausted: float | None) -> GitHubError:
        message = _message(data)
        retry_after = _header_number(headers, "retry-after")
        if status >= 500:
            quota.unavailable()
            return GitHubError("server_error", status=status, retryable=True, message=message)
        if status in (403, 429):
            if exhausted is not None:
                return self._limited(exhausted, status=status)
            if retry_after is not None or status == 429 or SECONDARY_TEXT in message.lower():
                after = min(float(retry_after), RETRY_AFTER_MAX_S) if retry_after is not None else None
                return self._limited(after or DEFAULT_RETRY_AFTER_S, status=status)
            header = headers.get("x-github-sso", "")
            sso = header.lower().startswith("required")
            link = sso_link(self.web_url, header) if sso else None
            return GitHubError("forbidden", status=status, message=message, sso=sso, sso_url=link)
        kind = _STATUS_KINDS.get(status, "invalid_response")
        return GitHubError(kind, status=status, message=message)

    def _fresh(
        self, method: str, relative: str, repo: str | None, endpoint: str, cached: quota.Cached
    ) -> GitHubResponse | None:
        """The kept answer while it is fresh (`quota.fresh_for`, a window that grows while the webhooks of the
        repository's owner are live, ADR-798 A1), else None - counted as a fallback read when only its window ended."""
        live = self.cache.is_live(repo, self.wall())
        window = quota.fresh_for(method, relative, quota.CALLER.get()[0], live=live) if self.fresh else 0.0
        kept = quota.keeps(relative, cached.raw, app=self.company_app is not None)
        if self.cache.fresh(cached, window, self.wall()) and kept:
            self.count(resource_of(self.api_url + relative), endpoint, "fresh")
            return replace(_from_cache(cached), kept=True)
        if live and window > 0 and self.cache.fallback(cached, window, self.wall()):
            self.meter.fallback(endpoint)  # no event ended this answer - only its window did (the slow poll)
        return None

    async def request(
        self,
        method: str,
        path: str,
        *,
        body: Mapping[str, object] | None = None,
        params: Mapping[str, str | int] | None = None,
        url: str | None = None,
        reads: bool = False,
    ) -> GitHubResponse:
        """One API request (`path` below the API URL, or an absolute `url` of a `Link` header on the API host); a `GET`
        is answered from the response cache where it can be, and joins the same read on its way (module docstring). A
        write request whose text breaks the rule of ADR-657 is refused before it is sent (`TextRefused`), and so is one
        that would take a pull request out of draft without a permit of the Ready rule (`ReadyRefused`, ADR-1298).
        `reads`: a `POST` that changes nothing (a GraphQL query, `graphql_read`) - admitted as a read of its type of
        work, and it neither ends fresh answers nor marks the step as writing."""
        if method.upper() in WRITE_METHODS:
            outgoing(method, path, url, body, params, reads=reads)
        write = method.upper() in WRITE_METHODS and not reads
        target = url if url is not None else self.api_url + path
        resource, endpoint, relative = resource_of(target), self._endpoint(method, target), self._relative(target)
        repo = quota.repo_of(relative)
        if write:
            # no answer of the repository kept before this write is fresh any more; its own answer stays after a write
            # of content (`quota.content_write`)
            self.cache.written(repo, relative)
        if write and (repo is not None or url is not None):
            # a write that changes something at GitHub (a repository, a GraphQL mutation; not an App token's mint):
            # the step's further reads finish it in the write lane (ADR-798, Review 2)
            quota.wrote()
        key, fixed = self._cache_key(method, target, params)
        cached = None if key is None else self.cache.get(key)
        if cached is not None and cached.etag is None:
            self.count(resource, endpoint, "cached")
            if cached.body_bytes < LARGE_ANSWER_BYTES:
                return _from_cache(cached)
            # the recursive tree listing of a whole repository (`commit.own_listing`): unpacked and parsed in the
            # `bulkio` pool, never in the event loop's thread
            return await bulkio.run(_from_cache, cached)
        kept = None if cached is None else self._fresh(method, relative, repo, endpoint, cached)
        if kept is not None:
            return kept
        scope = quota.scope_of(relative)
        generation = self.cache.generation(repo, scope)
        touched = self.cache.touched(repo, scope)
        ask = _Ask(
            method,
            target,
            body,
            params,
            resource,
            endpoint,
            key,
            fixed,
            cached,
            repo,
            generation,
            reads=reads,
            scope=scope,
            touched=touched,
        )
        if key is None:
            try:
                response, _ = await self._asked(ask)
            finally:
                if write:  # again at its end: a read begun while the write was on its way is stale as well
                    self.cache.written(repo, relative)
            return response
        # a read after a write or an event never joins one from before it: the flight counts every write and every event
        # of the repository, also for the repository's own answer, which a write of content leaves fresh (#2272) - a
        # joined read bypasses `quota.keeps`, and an empty repository's answer changes with its first branch
        writes, events = self.cache.generation(repo), self.cache.touched(repo, None)[0]
        flight = (key[0], f"{key[1]}#{generation}.{writes}#{touched[0]}.{touched[1]}.{events}")
        joined = self.flights.joined(flight)
        if joined is not None:
            shared = await asyncio.shield(joined)
            if shared is not None:
                self.count(resource, endpoint, "coalesced")
                return _from_cache(shared)
        future = self.flights.lead(flight)
        answer: quota.Cached | None = None
        try:
            response, answer = await self._asked(ask)
        finally:
            self.flights.land(flight, future, answer)
        return response

    def _saw(self, relative: str, data: object) -> None:
        """Remember the commits an answer of GitHub names (`objects.commits_named`)."""
        repo, commits = objects.commits_named(relative, data)
        for sha in commits:
            self.cache.saw_commit(repo, sha)

    def _proved(self, ask: _Ask, status: int) -> None:
        """Keep what GitHub's answer `status` says of the token's right to the read (`rights`)."""
        read = None if ask.key is None else rights.read_of(self._relative(ask.target))
        if read is not None and (status < 400 or status in rights.REFUSED):
            self.cache.proved((self._token_key, *read), self.wall() if status < 400 else None)

    def right_age(self, repo: str, reads: Iterable[str]) -> int | None:
        """The seconds, rounded up, since GitHub answered each of `reads` in `repo` to this client's reading token, of
        the oldest answer; None when it answered one of them never or by the clock not yet (`rights`)."""
        found = [self.cache.rights.get((self._token_key, repo.lower(), read)) for read in reads]
        known = [at for at in found if at is not None]
        if self._token is None or len(known) < len(found):
            return None
        age = self.wall() - min(known)
        return math.ceil(age) if age >= 0 and max(known) <= self.wall() else None

    async def _asked(self, ask: _Ask) -> tuple[GitHubResponse, quota.Cached | None]:
        """`_ask`, with the request named in a failure it raises (`GitHubError.call`, its endpoint) and the repository
        GitHub redirects (`GitHubError.moved`) or does not show the token (`GitHubError.missing`)."""
        try:
            return await self._ask(ask)
        except GitHubError as error:
            if not error.call:
                error.call = ask.endpoint
            if ask.repo is not None and error.status in MOVED:
                error.moved = moved_repo(self._relative(ask.target))
            if ask.repo is not None and ask.method == "GET" and error.kind == "not_found":
                error.missing = missing_repo(self._relative(ask.target))
            raise

    async def _ask(self, ask: _Ask) -> tuple[GitHubResponse, quota.Cached | None]:
        """Ask GitHub (the loop of `request`): the scheduler's admission and the rate gate first, then the request with
        `If-None-Match` of a kept answer; the response and the answer the same reads on their way get."""
        method, target, body, params = ask.method, ask.target, ask.body, ask.params
        resource, endpoint, key, fixed, cached = ask.resource, ask.endpoint, ask.key, ask.fixed, ask.cached
        waited = False
        while True:
            lane = self._admit(resource, "GET" if ask.reads else method)
            await self._gate_wait(resource, lane)
            content = None if body is None else json.dumps(body, separators=(",", ":")).encode("utf-8")
            headers = self._headers(read=method == "GET" or ask.reads)
            if content is not None:
                headers["Content-Type"] = "application/json"
            if cached is not None and cached.etag is not None:
                headers["If-None-Match"] = cached.etag
            request = self._client.build_request(method, target, headers=headers, params=params, content=content)
            status, answer_headers, raw = await self._send(request, MAX_BODY_BYTES)
            exhausted = self._note_limit(answer_headers, resource)
            self._proved(ask, status)
            if status == 304 and cached is not None:
                self.count(resource, endpoint, "not_modified")
                confirmed = replace(
                    cached, at=self.wall(), generation=ask.generation, scope=ask.scope, touched=ask.touched
                )
                assert key is not None  # a kept answer has a key
                self.cache.put(key, confirmed)
                return _from_cache(cached), confirmed
            self.count(resource, endpoint, "counted")
            self.gate.budget(resource).spend(*quota.CALLER.get(), lane=lane)
            if 200 <= status < 300:
                data = _parse(raw)
                self._saw(self._relative(target), data)
                etag = answer_headers.get("etag")
                entry = quota.Cached(
                    status,
                    raw,
                    tuple(answer_headers.multi_items()),
                    None if fixed else etag,
                    at=self.wall(),
                    repo=ask.repo,
                    generation=ask.generation,
                    scope=ask.scope,
                    touched=ask.touched,
                )
                if key is not None and (fixed or etag):
                    self.cache.put(key, await _packed(entry) if fixed else entry)
                return GitHubResponse(status, data, answer_headers), entry
            # once more after the gate's wait (`_gate_wait`, which a query with a REST fallback does not wait); a write
            # passes the gate unheld, so it waits for GitHub's reset here: GitHub refused it, no repeat comes before
            if status in (403, 429) and exhausted is not None and exhausted <= RATE_WAIT_MAX_S and not waited:
                waited = True
                if lane == "write" and exhausted > 0:
                    await self.sleep(exhausted)
                continue
            try:
                data = _parse(raw)
            except GitHubError:
                data = None
            refused = self._refusal(status, answer_headers, data, exhausted)
            if refused.kind == "rate_limited" and _held():  # GitHub's own refusal holds as the scheduler's would
                self.gate.budget(resource).waited(lane, refused.retry_after or 0.0)
            try:
                raise refused
            finally:  # its traceback holds this frame: the name would keep both bodies in a cycle (`httpshare`)
                del refused

    async def graphql(self, query: str, variables: Mapping[str, object]) -> dict[str, Any]:
        """One GraphQL request (`graphql_url`, the same headers and refusals as `request`) and its `data`. GitHub
        answers GraphQL failures with `200` and `errors`: an error of type `NOT_FOUND` is `not_found`, `FORBIDDEN`
        `forbidden`, any other `unprocessable` (GitHub's messages kept for classification only); an answer without a
        `data` object is `invalid_response`."""
        body = {"query": query, "variables": dict(variables)}
        answer = await self.request("POST", "", body=body, url=graphql_url(self.api_url))
        data = answer.data if isinstance(answer.data, dict) else {}
        errors = data.get("errors")
        if errors:
            items = [item for item in errors if isinstance(item, dict)] if isinstance(errors, list) else []
            raise graphql_failure(items, answer.status)
        found = data.get("data")
        if not isinstance(found, dict):
            raise GitHubError("invalid_response", status=answer.status)
        return found

    async def graphql_read(
        self, query: str, variables: Mapping[str, object]
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """One GraphQL query that only reads (`request` with `reads`: the lane of its type of work on the `graphql`
        budget; ADR-809 section 3): its `data` and its `errors`, both kept, because GitHub answers a query of many
        objects with the found ones and an error for each other one. An answer with neither a `data` object nor `null`
        is `invalid_response`; a refusal of the whole request is raised as by `request`."""
        body = {"query": query, "variables": dict(variables)}
        answer = await self.request("POST", "", body=body, url=graphql_url(self.api_url), reads=True)
        found = answer.data if isinstance(answer.data, dict) else {}
        data, errors = found.get("data"), found.get("errors")
        if data is not None and not isinstance(data, dict):
            raise GitHubError("invalid_response", status=answer.status)
        listed = [item for item in errors if isinstance(item, dict)] if isinstance(errors, list) else []
        if data is None and not listed:
            raise GitHubError("invalid_response", status=answer.status)
        return data, listed

    async def graphql_try(
        self, query: str, variables: Mapping[str, object]
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        """`graphql_read` of a caller that reads with REST when the query fails (ADR-1052 section 6: `pullquery`,
        `pullbatch`, the CI controller's open pull requests). It never waits for the `graphql` budget: while the budget
        is used up, or when GitHub answers that it is, it fails `rate_limited` at once instead of sleeping up to
        `RATE_WAIT_MAX_S`, so the caller reads with REST now. Its failure leaves the running step's note (`quota.Note`)
        as it was: the wait for the `graphql` reset, or GitHub's failure of the query, belongs to a request the REST
        fallback replaces, so it never makes the step wait for that reset or count as transient - the fallback's own
        failure notes its own."""
        token = _NO_WAIT.set(True)
        try:
            with note_kept():
                return await self.graphql_read(query, variables)
        finally:
            _NO_WAIT.reset(token)

    async def items(
        self, path: str, *, key: str | None = None, max_pages: int = 100, query: Mapping[str, str] | None = None
    ) -> list[Any]:
        """Every item of a paginated list (`per_page=100`, `Link: rel="next"`); `key` names the array inside an object
        answer (e.g. `installations`), `query` adds parameters to the first request (a next link carries them on, e.g.
        `filter=all` of the check runs). Only the path and query of a next link are used, below the configured API URL,
        so the token never leaves the configured host."""
        found: list[Any] = []
        url: str | None = None
        params: Mapping[str, str | int] | None = {**(query or {}), "per_page": PER_PAGE}
        call = self._endpoint("GET", self.api_url + path)
        for _ in range(max_pages):
            answer = await self.request("GET", path, params=params, url=url)
            page = answer.data.get(key) if key is not None and isinstance(answer.data, dict) else answer.data
            if not isinstance(page, list):
                raise GitHubError("invalid_response", status=answer.status, call=call)
            found.extend(page)
            match = _LINK_NEXT_RE.search(answer.headers.get("link", ""))
            if match is None:
                return found
            url, params = self._next_url(match.group(1)), None
        raise GitHubError("invalid_response", call=call)

    def _next_url(self, link: str) -> str:
        """The configured API URL with the path and query of a next link below the API base path."""
        base, parts = urlsplit(self.api_url), urlsplit(link)
        if not parts.path.startswith(base.path.rstrip("/") + "/"):
            raise GitHubError("invalid_response")
        query = f"?{parts.query}" if parts.query else ""
        return f"{base.scheme}://{base.netloc}{parts.path}{query}"

    async def web_form(self, path: str, form: Mapping[str, str]) -> GitHubResponse:
        """`POST` of a form to the web host (device flow), JSON answer requested; no token is sent."""
        headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
        request = self._client.build_request("POST", self.web_url + path, headers=headers, data=dict(form))
        status, answer_headers, raw = await self._send(request, MAX_BODY_BYTES)
        if not 200 <= status < 300:
            raise self._refusal(status, answer_headers, None, None)
        return GitHubResponse(status, _parse(raw), answer_headers)

    async def location(self, path: str, *, allowed: Callable[[str, str], bool] = codeload_allowed) -> str:
        """The target of an API redirect (`GET path`, never followed): GitHub answers a tarball with a short-lived link
        of its codeload host that carries its own grant for that one archive (ML-20: the device a CI check is placed
        on downloads the head itself, and no token of this client leaves it). A target `allowed` refuses, or an answer
        that is no redirect, is `invalid_response`; it is counted like `download`."""
        lane = self._admit("core", "GET")
        await self._gate_wait("core", lane)
        request = self._client.build_request("GET", self.api_url + path, headers=self._headers(read=True))
        try:
            response = await self._client.send(request, stream=True)
            try:
                self.count("core", self._endpoint("GET", self.api_url + path), "counted")
                exhausted = self._note_limit(response.headers)  # first: the request counts in the window it names
                self.gate.budget("core").spend(*quota.CALLER.get(), lane=lane)
                self._owned(quota.owner_of(self._relative(str(request.url)), b""))
                if response.status_code in REDIRECTS:
                    location = response.headers.get("location", "")
                    if not allowed(self.web_url, location):
                        raise GitHubError("invalid_response", status=response.status_code)
                    return str(location)
                raw = await response.aread()
                if 200 <= response.status_code < 300:
                    raise GitHubError("invalid_response", status=response.status_code)
                refused = self._refusal(response.status_code, response.headers, _safe(raw[:MAX_BODY_BYTES]), exhausted)
                if refused.kind == "rate_limited":
                    self.gate.budget("core").waited(lane, refused.retry_after or 0.0)
                try:
                    raise refused
                finally:  # no cycle (`_ask`)
                    del refused
            finally:
                await response.aclose()
        except httpx.HTTPError as error:
            quota.unavailable()
            raise GitHubError("unreachable", retryable=True, cause=type(error).__name__) from None

    async def download(
        self,
        path: str,
        write: Callable[[bytes], Awaitable[None] | None],
        *,
        max_bytes: int,
        allowed: Callable[[str, str], bool] = codeload_allowed,
    ) -> int:
        """Stream an API download (`GET path`) into `write` (a plain or an awaitable callable: a `bulkio.FileSink`
        writes outside the event loop's thread, HOT-49), following one redirect without the token to a target
        `allowed(web_url, location)` accepts - the codeload host of the web URL (tarballs), `log_allowed` for a job
        log; the number of bytes. More than `max_bytes` is `invalid_response`."""
        lane = self._admit("core", "GET")
        await self._gate_wait("core", lane)
        request = self._client.build_request("GET", self.api_url + path, headers=self._headers(read=True))
        try:
            response = await self._client.send(request, stream=True)
            try:
                self.count("core", self._endpoint("GET", self.api_url + path), "counted")
                exhausted = self._note_limit(response.headers)  # first: the request counts in the window it names
                self.gate.budget("core").spend(*quota.CALLER.get(), lane=lane)
                self._owned(quota.owner_of(self._relative(str(request.url)), b""))  # by the owner's hook (ADR-2032 S0)
                if response.status_code in REDIRECTS:
                    location = response.headers.get("location", "")
                    if not allowed(self.web_url, location):
                        raise GitHubError("invalid_response", status=response.status_code)
                    await response.aclose()
                    plain = self._client.build_request("GET", location, headers={"User-Agent": USER_AGENT})
                    response = await self._client.send(plain, stream=True)
                if not 200 <= response.status_code < 300:
                    raw = await response.aread()
                    # a refusal for the primary limit is `rate_limited`, not `forbidden` (HOT-52)
                    refused = self._refusal(
                        response.status_code, response.headers, _safe(raw[:MAX_BODY_BYTES]), exhausted
                    )
                    if refused.kind == "rate_limited":
                        self.gate.budget("core").waited(lane, refused.retry_after or 0.0)
                    try:
                        raise refused
                    finally:  # no cycle (`_ask`)
                        del refused
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    if total > max_bytes:
                        raise GitHubError("invalid_response", status=response.status_code)
                    written = write(chunk)
                    if inspect.isawaitable(written):
                        await written
                return total
            finally:
                await response.aclose()
        except httpx.HTTPError as error:
            quota.unavailable()
            raise GitHubError("unreachable", retryable=True, cause=type(error).__name__) from None

    async def upload_pack(
        self, repo: str, body: bytes, write: Callable[[bytes], Awaitable[None] | None], *, quick: bool = False
    ) -> int:
        """A Git fetch (smart HTTP, protocol version 2, HOT-58) or a listing of refs: `POST
        <web>/<repo>.git/git-upload-pack` with `body` (`gitwire.fetch_request`, `gitwire.refs_request`), the answer
        streamed into `write`; the number of bytes (`_git`). `quick`: a question GitHub answers without computing a
        large pack, so silence means that it does not answer, and the way over REST must not wait for it."""
        headers = {
            "Content-Type": "application/x-git-upload-pack-request",
            "Accept": "application/x-git-upload-pack-result",
            "Git-Protocol": "version=2",
        }
        return await self._git("POST git-upload-pack", f"{repo}.git/git-upload-pack", headers, body, write, quick=quick)

    async def receive_pack_refs(self, repo: str, write: Callable[[bytes], Awaitable[None] | None]) -> int:
        """What GitHub offers to a push: `GET <web>/<repo>.git/info/refs?service=git-receive-pack`, the request Git's
        HTTP protocol asks for before a push, streamed into `write` (`gitsend.Offer`; `_git`)."""
        path = f"{repo}.git/info/refs?service=git-receive-pack"
        return await self._git("GET info/refs", path, {"Accept": "*/*"}, None, write, quick=True)

    async def receive_pack(self, repo: str, body: bytes, write: Callable[[bytes], Awaitable[None] | None]) -> int:
        """A Git push (smart HTTP): `POST <web>/<repo>.git/git-receive-pack` with `body` (`gitsend.request`), the
        report streamed into `write` (`_git`). It is a write to the repository: its fresh answers end at both ends and
        the step's further requests are writes, as after a write over REST (`request`)."""
        headers = {
            "Content-Type": "application/x-git-receive-pack-request",
            "Accept": "application/x-git-receive-pack-result",
        }
        named = f"/repos/{repo}"
        self.cache.written(quota.repo_of(named), f"{named}/git/refs")
        quota.wrote()
        try:
            return await self._git("POST git-receive-pack", f"{repo}.git/git-receive-pack", headers, body, write)
        finally:
            self.cache.written(quota.repo_of(named), f"{named}/git/refs")

    async def _git(
        self,
        label: str,
        path: str,
        headers: Mapping[str, str],
        body: bytes | None,
        write: Callable[[bytes], Awaitable[None] | None],
        *,
        quick: bool = False,
    ) -> int:
        """One request of Git's smart HTTP protocol, its answer streamed into `write`; the number of bytes. The token
        goes as HTTP Basic credential (`x-access-token`, the form Git over HTTPS takes for every token kind) to the
        configured web host only; a redirect is never followed (`invalid_response`), refusals are classified as API
        answers (a `401` or `404`: the token does not reach the repository). Git traffic does not count against the REST
        quota; the meter counts it under `label`. The timeout is `UPLOAD_PACK_TIMEOUT_S`: GitHub may compute the pack of
        a large repository for a while before the first byte; for the connection, and all of a `quick` request, it is
        `TIMEOUT_S`. A large body goes in pieces, so its encryption never holds up the event loop."""
        sent = {**headers, "User-Agent": GIT_USER_AGENT}
        if self._token is not None:
            secret = base64.b64encode(f"x-access-token:{self._token}".encode()).decode()
            sent["Authorization"] = f"Basic {secret}"
        method, url = label.split(" ", 1)[0], f"{self.web_url}/{path}"
        content: bytes | AsyncIterator[bytes] | None = body
        if body is not None and len(body) > GIT_PIECE_BYTES:
            sent["Content-Length"] = str(len(body))
            content = _pieces(body)
        timeout = httpx.Timeout(TIMEOUT_S if quick else UPLOAD_PACK_TIMEOUT_S, connect=TIMEOUT_S)
        request = self._client.build_request(method, url, headers=sent, content=content, timeout=timeout)
        try:
            response = await self._client.send(request, stream=True)
            try:
                self.meter.count(label, "counted")
                self._owned(path.split("/", 1)[0].lower())  # the Git request by its owner's hook (ADR-2032 S0)
                if response.status_code in REDIRECTS:
                    raise GitHubError("invalid_response", status=response.status_code)
                if not 200 <= response.status_code < 300:
                    raw = bytearray()
                    async for piece in response.aiter_bytes():
                        raw += piece[: MAX_REFUSAL_BYTES - len(raw)]
                        if len(raw) >= MAX_REFUSAL_BYTES:
                            break
                    raise self._refusal(response.status_code, response.headers, _safe(bytes(raw)), None)
                total = 0
                async for chunk in response.aiter_bytes():
                    total += len(chunk)
                    written = write(chunk)
                    if inspect.isawaitable(written):
                        await written
                return total
            finally:
                await response.aclose()
        except httpx.HTTPError as error:
            quota.unavailable()
            raise GitHubError("unreachable", retryable=True, cause=type(error).__name__) from None


async def _pieces(body: bytes) -> AsyncIterator[bytes]:
    for at in range(0, len(body), GIT_PIECE_BYTES):
        yield body[at : at + GIT_PIECE_BYTES]


def _from_cache(cached: quota.Cached) -> GitHubResponse:
    return GitHubResponse(cached.status, _parse(cached.body), httpx.Headers(list(cached.headers)))


async def _packed(entry: quota.Cached) -> quota.Cached:
    """`quota.pack`, for a large answer in the `bulkio` pool."""
    if len(entry.raw) < PACK_INLINE_BYTES:
        return quota.pack(entry)
    return await bulkio.run(quota.pack, entry)


def _safe(raw: bytes) -> object:
    try:
        return _parse(raw)
    except GitHubError:
        return None
