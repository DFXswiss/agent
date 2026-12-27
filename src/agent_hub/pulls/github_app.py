"""The hub's own read-only GitHub App client (ADR-1137 section 2 and the rate budget of section 3).

- `credentials`: the App's ID, the installation's ID and the private key from `AGENT_HUB_GITHUB_APP_ID`,
  `AGENT_HUB_GITHUB_APP_INSTALLATION_ID` and `AGENT_HUB_GITHUB_APP_KEY` (the PEM in base64). All three or none: none
  is the only switch, the reader then does not run and every answer says `reader: "not_configured"`
  (`reader_status(None)`); one or two of them, or a value out of form, is a `ConfigError` that names the variables
  and the rule, never a value.
- `app_jwt`: the App JWT, RS256, signed in memory with `cryptography` (already a dependency of the hub; no JWT
  library), valid 9 minutes (`iat` 60 seconds back for clock drift, as GitHub recommends).
- `GitHubApp`: exchanges the JWT for an installation token (`POST /app/installations/{id}/access_tokens`, the one
  REST call), keeps it in memory only and renews it 50 minutes after it was issued, or 5 minutes before GitHub's
  `expires_at` when that comes first; a 401 drops it, so the next call takes a new one. `graphql` sends one query
  (`POST /graphql`) that must ask `rateLimit { remaining resetAt }` and must not name `markPullRequestReadyForReview`
  (`READY`, ADR-1298).
- `RateGuard`: below `SLOW_BELOW` (1,000) remaining points the reconciliation stretches to 300 seconds, below
  `PAUSE_BELOW` (200) no query is sent until `resetAt`; a primary limit spent or a secondary rate limit
  (`retry-after`, `x-ratelimit-remaining: 0`, 429, a GraphQL `RATE_LIMITED` error) holds every query until the time
  GitHub names (60 seconds when it names none, one day when it names a later time). While paused or held every query
  and every token exchange is refused `throttled` before any request, also a call that waited for another one's
  exchange (the caller queues its reads; only writes from a payload go on), and the reader is `throttled` with
  `reset_at`. Readings of concurrent answers are monotonic (`RateGuard.observe`): within one window the lowest
  `remaining` counts, a later window replaces it and an earlier one is ignored.
- The hub's meter (`agent_hub.github_budgets.hub_meter`, ADR-1914 section 2a): every request names its credential, so
  ADR-2032 S0's counter counts it under it (`github_calls.identified`, the one count of the hub's requests); every
  answer's rate headers and every held request - refused `throttled` by the guard or `rate_limited` by GitHub - are
  measured in the meter, so the installation appears in the capacity view and each hold is a
  recorded defect; the token exchange, a request with the App's JWT, counts in the App's own bucket (`app:<id>`),
  never in the installation's - its answer, its rate limit and the guard's refusal before it alike.

Every failure is a `GitHubAppError` with a `code`: `unauthorized` (401), `forbidden` (403, GraphQL `FORBIDDEN`),
`not_found` (404, GraphQL `NOT_FOUND`), `rate_limited`, `throttled` (refused by the guard before any request),
`unavailable` (5xx), `timeout`, `unreachable` (transport), `invalid_answer` (a body that cannot be decoded, is no
JSON of the expected shape, is nested too deeply to parse, or is longer than `MAX_BODY_BYTES`) and `refused` (any
other status, a redirect included, which is never followed). Its text is the code and the status only: no body,
no header, no key and no token. Nothing is logged. Apart from its text it keeps GitHub's own `message` (the `message`
of a REST answer's JSON, else of the first GraphQL error; `github_message`: printable characters only, whitespace
folded, at most `MESSAGE_CHARS`), so the reader can record why GitHub refused a read (ADR-1316 P5) - such as
"API rate limit exceeded for installation ID 1." -, never a body or a header beyond it.
"""

from __future__ import annotations

import asyncio
import base64
import json
import re
import threading
import time
import weakref
from collections import OrderedDict
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from types import MappingProxyType
from typing import Any, ClassVar, Literal

import httpx
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from agent_hub import github_calls, github_echo
from agent_hub.config import GITHUB_APP_ID, GITHUB_APP_INSTALLATION_ID, GITHUB_APP_KEY, ConfigError
from agent_hub.github_access import NOT_FOUND, _minted, repo_of_path, repo_of_variables
from agent_hub.github_budgets import hub_meter
from agent_hub.http import timing

API_URL = "https://api.github.com"
API_VERSION = "2022-11-28"
USER_AGENT = "agent-hub-reader"
READY = "markpullrequestreadyforreview"
"""The GraphQL mutation that marks a pull request ready, case-folded: `graphql` refuses a query that names it, in any
case and with any whitespace inside (ADR-1298; the runner's `ready_shapes.names_ready`, which the hub does not
import)."""
JWT_SECONDS = 9 * 60
JWT_BACKDATE_SECONDS = 60
TOKEN_RENEW_SECONDS = 50 * 60
TOKEN_EXPIRY_MARGIN_SECONDS = 5 * 60
TIMEOUT_SECONDS = 20.0
MAX_BODY_BYTES = 8 * 1024 * 1024
MIN_KEY_BITS = 2048
SLOW_BELOW = 1000
PAUSE_BELOW = 200
RECONCILE_SECONDS = 60
SLOW_RECONCILE_SECONDS = 300
HOLD_SECONDS = 60
"""How long every query waits after a rate limit answer that names no time (GitHub: at least one minute)."""
ETAGS_MAX = 4096
"""The REST addresses whose ETag and answer `GitHubApp.rest` keeps (ADR-1316 P5), the least recently used dropped."""
ETAGS_MAX_BYTES = 32 * 1024 * 1024
"""The bytes of GitHub's answers (the JSON as it arrived) the ETag cache of one client keeps at most, the least
recently used dropped first (`KeptAnswers`). The count `ETAGS_MAX` alone bounds no memory: every new head and every
move of a base names new addresses (the checks and statuses of a new merge commit, and until task 01a29f27 also the
comparisons and commits with their files, which `carries_code` keeps out since), and such an answer runs to hundreds of
KiB, kept as parsed JSON at two to four times its bytes. The production hub's reader filled its cache with them until
the container's memory limit ended the process, every 30 minutes at the end (2026-12-19 to 2026-12-22). Measured with
200 open pull requests at the production rate: without code-bearing answers the cache held 42.5 MiB at 4096 addresses
with no byte bound, and 32 MiB gave exactly as many 304 answers (6,764 of 17,945 reads) at 31 MiB less resident memory;
the addresses of old heads and bases, which no build reads again, are the ones dropped."""
ETAGS_MAX_ANSWER_BYTES = 1024 * 1024
"""An answer longer than this is not kept at all, so one large answer (a merge commit with hundreds of files) never
pushes the working set out; its next read is a full one."""
MAX_WAIT_SECONDS = 24 * 3600
"""The latest a hold or a reset GitHub names may lie ahead: a later (or absurd) time is taken as this one, so every
time the guard keeps can be written as a date (`iso`). GitHub's hourly window never names more than an hour."""

ReaderState = Literal["ok", "slow", "throttled"]

_ID_RE = re.compile(r"[1-9][0-9]{0,19}")
_INT_RE = re.compile(r"[0-9]{1,15}")
MAX_TOKEN_CHARS = 4096
"""An installation token is `ghs_<app id>_<JWT>` since GitHub's stateless tokens (2026): about 520 characters with
no documented maximum, so the bound is generous; the characters are those of a JWT, safe in a header."""
_TOKEN_RE = re.compile(rf"[A-Za-z0-9_.-]{{1,{MAX_TOKEN_CHARS}}}")
READ_PERMISSIONS: Mapping[str, str] = MappingProxyType(
    {
        "actions": "read",
        "checks": "read",
        "contents": "read",
        "issues": "read",
        "metadata": "read",
        "pull_requests": "read",
        "statuses": "read",
    }
)
"""The reads of the pull reader and every job that reads with its client, exactly the permissions of the one App's
operation `pulls.read` (`dfx_app.json`, ADR-1759): the token of a provisioned installation is narrowed to them, so an
installation that may write never lends the reader a token that can (ADR-1778)."""
TOKEN_NOT_AS_ASKED = "token_not_as_asked"
"""The message of an exchange whose answer is not exactly the asked token (`GitHubApp._exchange`)."""
_SECONDARY = b"secondary rate limit"
MESSAGE_CHARS = 200
"""The longest GitHub message an error keeps (`github_message`)."""
_UNPRINTABLE = re.compile(r"[^ -~]+")


def github_message(value: object) -> str | None:
    """GitHub's message as an error keeps it (module docstring): runs of characters outside printable ASCII become one
    space, whitespace is folded and the text cut to `MESSAGE_CHARS`; None for no text or an empty one."""
    if not isinstance(value, str):
        return None
    found = " ".join(_UNPRINTABLE.sub(" ", value).split())[:MESSAGE_CHARS].rstrip()
    return found or None


class GitHubAppError(Exception):
    """A failed call of the App client: `code` (module docstring), the HTTP `status` when there was one, `reset_at`
    (epoch seconds) for `rate_limited` and `throttled`, the GraphQL error `types` of a failed query and GitHub's own
    `message` (`github_message`, None when GitHub named none)."""

    def __init__(
        self,
        code: str,
        status: int | None = None,
        *,
        reset_at: float | None = None,
        types: tuple[str, ...] = (),
        message: str | None = None,
    ) -> None:
        super().__init__(code if status is None else f"{code} ({status})")
        self.code = code
        self.status = status
        self.reset_at = reset_at
        self.types = types
        self.message = message


@dataclass(frozen=True)
class AppCredentials:
    """The App's ID, the installation's ID and the private key; the key is never printed."""

    app_id: int
    installation_id: int
    key: rsa.RSAPrivateKey = field(repr=False)


@dataclass(frozen=True)
class GraphQLIssue:
    """One entry of a GraphQL answer's `errors`: its `type` (`UNKNOWN` when GitHub names none), `path` and GitHub's
    `message` (`github_message`)."""

    type: str
    path: tuple[str | int, ...]
    message: str | None = None


@dataclass(frozen=True)
class GraphQLAnswer:
    """The `data` of a query and the errors of its failed parts (a partial answer has both)."""

    data: dict[str, Any]
    issues: tuple[GraphQLIssue, ...] = ()


@dataclass(frozen=True)
class _Token:
    value: str = field(repr=False)
    renew_at: float


def _value(environ: Mapping[str, str], name: str) -> str | None:
    value = environ.get(name)
    return None if value is None or value == "" else value


def _id(name: str, value: str) -> int:
    if _ID_RE.fullmatch(value) is None:
        raise ConfigError(f"{name} must be a positive decimal number of at most 20 digits")
    return int(value)


def _key(value: str) -> rsa.RSAPrivateKey:
    rule = f"{GITHUB_APP_KEY} must be the base64 of an RSA private key in PEM, unencrypted, {MIN_KEY_BITS} bits or more"
    try:
        key = serialization.load_pem_private_key(base64.b64decode("".join(value.split()), validate=True), None)
    except (ValueError, TypeError, UnsupportedAlgorithm):
        raise ConfigError(rule) from None
    if not isinstance(key, rsa.RSAPrivateKey) or key.key_size < MIN_KEY_BITS:
        raise ConfigError(rule)
    return key


def credentials(environ: Mapping[str, str]) -> AppCredentials | None:
    """The App's credentials from the environment; None when none of the three variables is set (module docstring)."""
    app_id, installation_id, key = (
        _value(environ, name) for name in (GITHUB_APP_ID, GITHUB_APP_INSTALLATION_ID, GITHUB_APP_KEY)
    )
    if app_id is None and installation_id is None and key is None:
        return None
    if app_id is None or installation_id is None or key is None:
        raise ConfigError(f"{GITHUB_APP_ID}, {GITHUB_APP_INSTALLATION_ID} and {GITHUB_APP_KEY} must be set together")
    return AppCredentials(
        app_id=_id(GITHUB_APP_ID, app_id),
        installation_id=_id(GITHUB_APP_INSTALLATION_ID, installation_id),
        key=_key(key),
    )


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _segment(value: Mapping[str, Any]) -> str:
    return _b64url(json.dumps(value, separators=(",", ":"), sort_keys=True).encode("ascii"))


def app_jwt(app: AppCredentials, now: float) -> str:
    """The App JWT at `now` (epoch seconds): RS256, `iss` the App's ID, valid until 9 minutes after `now`."""
    claims = {"iat": int(now) - JWT_BACKDATE_SECONDS, "exp": int(now) + JWT_SECONDS, "iss": str(app.app_id)}
    signing_input = f"{_segment({'alg': 'RS256', 'typ': 'JWT'})}.{_segment(claims)}"
    signature = app.key.sign(signing_input.encode("ascii"), padding.PKCS1v15(), hashes.SHA256())
    return f"{signing_input}.{_b64url(signature)}"


def _int(value: str | None) -> int | None:
    return None if value is None or _INT_RE.fullmatch(value) is None else int(value)


def _instant(value: object) -> float | None:
    """Epoch seconds of an ISO 8601 time with a zone (GitHub's `resetAt`, `expires_at`); None for anything else."""
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value)
    except ValueError:
        return None
    return None if found.tzinfo is None else found.timestamp()


def iso(instant: float) -> str:
    """An instant as GitHub writes it (`2026-12-14T12:00:00Z`)."""
    return datetime.fromtimestamp(instant, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _json(body: bytes) -> Any:
    try:
        return json.loads(body)
    except (ValueError, RecursionError):
        return None


@dataclass
class RateGuard:
    """The rate budget of ADR-1137 section 3 for the one installation (module docstring)."""

    remaining: int | None = None
    reset_at: float | None = None
    hold_until: float | None = None
    limit: int | None = None
    """The account's quota per window as GitHub's last answer named it (`x-ratelimit-limit`), shown only."""

    def observe(self, remaining: int, reset_at: float) -> None:
        """Take a reading of an answer, monotonic against answers that arrive out of order: a later window
        (`reset_at`) replaces the reading, the same window keeps its lowest `remaining` (an older answer that arrives
        late never raises it), and an earlier window is ignored. Every threshold (`PAUSE_BELOW`, `SLOW_BELOW`) reads
        only this reading."""
        if self.reset_at is None or reset_at > self.reset_at:
            self.remaining, self.reset_at = remaining, reset_at
        elif reset_at == self.reset_at:
            self.remaining = remaining if self.remaining is None else min(self.remaining, remaining)

    def hold(self, until: float) -> None:
        self.hold_until = until if self.hold_until is None else max(self.hold_until, until)

    def _held(self, now: float) -> bool:
        return self.hold_until is not None and now < self.hold_until

    def _below(self, bound: int, now: float) -> bool:
        return (
            self.remaining is not None and self.reset_at is not None and now < self.reset_at and self.remaining < bound
        )

    def paused_until(self, now: float) -> float | None:
        """Until when every query waits; None while the reader may read."""
        held = self.hold_until if self._held(now) else None
        low = self.reset_at if self._below(PAUSE_BELOW, now) else None
        found = [value for value in (held, low) if value is not None]
        return max(found) if found else None

    def state(self, now: float) -> ReaderState:
        if self.paused_until(now) is not None:
            return "throttled"
        return "slow" if self._below(SLOW_BELOW, now) else "ok"

    def left_below(self, share: float, now: float) -> bool:
        """Whether less than `share` of the window's quota (`limit`) is left in the reading; False while no answer
        named the quota or the reading's window is over."""
        return self.limit is not None and self._below(int(self.limit * share), now)

    def reconcile_seconds(self, now: float) -> int | None:
        """The period of the reconciliation: 60 seconds, 300 below 1,000 remaining points, None while paused."""
        return {"ok": RECONCILE_SECONDS, "slow": SLOW_RECONCILE_SECONDS, "throttled": None}[self.state(now)]

    def admits(self, now: float) -> bool:
        """No query is sent while held or below 200 remaining points, whatever it is for (ADR-1137 section 3)."""
        return self.paused_until(now) is None


def _bounded(at: float, now: float) -> float:
    return min(at, now + MAX_WAIT_SECONDS)


def _hold_until(status: int, headers: httpx.Headers, body: bytes, now: float) -> float | None:
    """The time a rate limit answer names (at most `MAX_WAIT_SECONDS` ahead), or None when it is no rate limit."""
    until = _named_hold(status, headers, body, now)
    return None if until is None else _bounded(until, now)


def _named_hold(status: int, headers: httpx.Headers, body: bytes, now: float) -> float | None:
    retry_after = _int(headers.get("retry-after"))
    if retry_after is not None:
        return now + retry_after
    if headers.get("x-ratelimit-remaining") == "0":
        reset = _int(headers.get("x-ratelimit-reset"))
        return now + HOLD_SECONDS if reset is None else float(reset)
    if status == 429 or _SECONDARY in body.lower():
        return now + HOLD_SECONDS
    return None


def _code(status: int) -> str:
    if status == 401:
        return "unauthorized"
    if status == 403:
        return "forbidden"
    if status == 404:
        return "not_found"
    return "unavailable" if status >= 500 else "refused"


def _issues(errors: object) -> tuple[GraphQLIssue, ...]:
    if errors is None:
        return ()
    if not isinstance(errors, list):
        return (GraphQLIssue("UNKNOWN", ()),)
    return tuple(_issue(item) for item in errors)


def _issue(item: object) -> GraphQLIssue:
    found = item if isinstance(item, dict) else {}
    kind, path = found.get("type"), found.get("path")
    steps = tuple(step for step in path if isinstance(step, str | int)) if isinstance(path, list) else ()
    return GraphQLIssue(kind if isinstance(kind, str) else "UNKNOWN", steps, github_message(found.get("message")))


def _first_message(issues: tuple[GraphQLIssue, ...]) -> str | None:
    """The message of the first GraphQL error that names one."""
    return next((issue.message for issue in issues if issue.message is not None), None)


def _rest_message(body: bytes) -> str | None:
    """The `message` of a REST answer's JSON body (`github_message`), None for any other body."""
    found = _json(body)
    return github_message(found.get("message")) if isinstance(found, dict) else None


def _rate(data: Mapping[str, Any]) -> tuple[int, float] | None:
    rate = data.get("rateLimit")
    if not isinstance(rate, dict):
        return None
    remaining, reset_at = rate.get("remaining"), _instant(rate.get("resetAt"))
    if type(remaining) is not int or reset_at is None:
        return None
    return remaining, reset_at


def _query_code(types: tuple[str, ...]) -> str:
    if "NOT_FOUND" in types:
        return "not_found"
    return "forbidden" if "FORBIDDEN" in types else "refused"


async def _body(response: httpx.Response) -> bytes:
    found = bytearray()
    async for chunk in response.aiter_bytes():
        found += chunk
        if len(found) > MAX_BODY_BYTES:
            raise GitHubAppError("invalid_answer", response.status_code)
    return bytes(found)


_CODE_PATH_RE = re.compile(r"/repos/[^/]+/[^/]+/(?:compare/.+|git/blobs/[^/]+|pulls/[0-9]+/files|commits/[^/]+)")
"""The REST answers that carry code: a comparison (its files with patches), a git blob, a pull request's files with
patches and one commit with its files and patches. Not a commit's check runs or statuses (`commits/{sha}/check-runs`,
`/status`), which carry none, and not the configuration and text files the rules read at a ref (`contents`): those are
kept on purpose, so a file costs one counted request per tip of its branch (`automerge.rules.text_read`)."""


def carries_code(path: str) -> bool:
    """Whether the answer of `path` carries code or file content (`_CODE_PATH_RE`): such an answer is never kept in a
    client's ETag cache, whatever the caller asks (E-67, ADR-1468: no copy of code stays in the process beyond its
    caller; task 01a29f27, where such answers filled the cache of the production reader)."""
    return _CODE_PATH_RE.fullmatch(path) is not None


EtagKey = tuple[str, tuple[tuple[str, str], ...]]
"""A REST address of the ETag cache: the path and its sorted query."""
_KEPT: weakref.WeakValueDictionary[int, KeptAnswers] = weakref.WeakValueDictionary()
"""Every ETag cache of the process by its `id`, gone with its client (`kept_totals`)."""
_KEPT_LOCK = threading.Lock()


class KeptAnswers(Mapping[EtagKey, tuple[str, Any, str]]):
    """The ETag cache of one client (`GitHubApp.rest`, `agent_hub.dfx_app.reader_app.ReaderApp.rest`): the ETag, JSON
    and `Link` header of each REST address kept, the least recently used first, bounded by the number of addresses and
    by the bytes of their answers (`keep`, its only way in); `bytes` is the sum the bound counts. Every cache of the
    process is listed for the line `hub.memory` (`kept_totals`)."""

    def __init__(self) -> None:
        self._entries: OrderedDict[EtagKey, tuple[str, Any, str]] = OrderedDict()
        self._sizes: dict[EtagKey, int] = {}
        self.bytes = 0
        with _KEPT_LOCK:
            _KEPT[id(self)] = self

    def __getitem__(self, key: EtagKey) -> tuple[str, Any, str]:
        return self._entries[key]

    def __iter__(self) -> Iterator[EtagKey]:
        return iter(self._entries)

    def __len__(self) -> int:
        return len(self._entries)

    def move_to_end(self, key: EtagKey) -> None:
        """Mark `key` as the most recently used (an answer of GitHub's `304`); nothing when it is no longer kept: a read
        that ran beside this one may have dropped it while this one waited for GitHub (`keep`), and the `304` is then
        still answered from the copy its caller took (Review 2 of #2576: before, the `KeyError` ended the reader's
        pass)."""
        if key in self._entries:
            self._entries.move_to_end(key)

    def keep(self, key: EtagKey, value: tuple[str, Any, str], size: int, max_count: int, max_bytes: int) -> None:
        """Keep `value` (ETag, JSON, `Link`) of an answer of `size` bytes under `key` as the newest entry, then drop the
        oldest until at most `max_count` addresses and `max_bytes` bytes are kept; an answer longer than
        `ETAGS_MAX_ANSWER_BYTES` is not kept, and replaces nothing but the older answer of its own address."""
        self._forget(key)
        if size > ETAGS_MAX_ANSWER_BYTES:
            return
        self._entries[key] = value
        self._sizes[key] = size
        self.bytes += size
        while self._entries and (len(self._entries) > max_count or self.bytes > max_bytes):
            self._forget(next(iter(self._entries)))

    def _forget(self, key: EtagKey) -> None:
        if self._entries.pop(key, None) is not None:
            self.bytes -= self._sizes.pop(key)

    def drop(self, key: EtagKey) -> None:
        """Forget the answer of `key`, if one is kept."""
        self._forget(key)

    def clear(self) -> None:
        """Forget every kept answer."""
        self._entries.clear()
        self._sizes.clear()
        self.bytes = 0


def kept_totals() -> tuple[int, int]:
    """The addresses and bytes every ETag cache of the process keeps now (`KeptAnswers`), for the line `hub.memory`;
    read without the caches' owners, so a figure may be one answer behind."""
    with _KEPT_LOCK:
        caches = list(_KEPT.values())
    return sum(len(cache) for cache in caches), sum(cache.bytes for cache in caches)


class GitHubApp:
    """The client of one App installation (module docstring). One per hub process: it holds the token and the rate
    guard of the installation in memory."""

    concurrent_reads: ClassVar[bool] = True
    """Whether requests of this client run beside each other on its event loop (`httpx`'s asynchronous transport), so
    several builds of the facts of auto-merge read at once (`agent_hub.automerge.hubfacts.at_once`)."""

    def __init__(
        self,
        app: AppCredentials,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        clock: Callable[[], float] = time.time,
        api_url: str = API_URL,
        scope: Callable[[str], bool] | None = None,
        permissions: Mapping[str, str] | None = None,
    ) -> None:
        self._app = app
        self._transport = transport
        self._clock = clock
        self._api_url = api_url
        self._permissions = None if permissions is None else dict(permissions)
        """The exact permissions of the installation token (`READ_PERMISSIONS` for the hub's clients,
        `github_access.client_for`): asked for in the exchange and required back exactly, with an installation token
        and a valid expiry outside `TOKEN_EXPIRY_MARGIN_SECONDS`, else nothing is used or kept (ADR-1778). None only for
        a client a test builds for its own fake: it asks for the installation's permissions as before."""
        self._scope = scope
        """The authorized scope of the organization's installation (`agent_hub.github_access`, ADR-1778): a repository
        it does not cover is refused `not_found` before a token is asked or a request sent. The hub builds every
        client with one (`github_access.client_of`); None only for a client a test builds for its own fake."""
        self._token: _Token | None = None
        self._lock = asyncio.Lock()
        self.guard = RateGuard()
        self.meter_identity = hub_meter.identity_of(app.installation_id)
        """The installation as the hub's meter names it (`agent_hub.github_budgets.hub_meter`, ADR-1914 section 2a):
        every answer and every hold of this client is measured there, in the lane `read`."""
        self.etags = KeptAnswers()
        """The ETag, JSON and `Link` header of the REST addresses read (`rest`), the least recently used first."""

    def __repr__(self) -> str:
        return f"GitHubApp(app_id={self._app.app_id}, installation_id={self._app.installation_id})"

    def _scoped(self, repo: str | None) -> None:
        """Refuse `not_found` a call whose repository the scope does not cover, and one that names none, before
        anything is sent (`scope`, ADR-1778); a client without a scope passes every call."""
        if self._scope is not None and (repo is None or not self._scope(repo)):
            raise GitHubAppError(NOT_FOUND, 404)

    def guard_on(self, repo: str) -> RateGuard:
        """The rate guard of the installation that reads `repo` (`owner/name`): this client has one installation and one
        guard; `dfx_app.reader_app.ReaderApp` answers a further installation's own (ADR-2842)."""
        return self.guard

    def status(self) -> dict[str, Any]:
        """The reader's state for every answer: `ok` with the reconciliation's period, or `throttled` with
        `reset_at`."""
        now = self._clock()
        until = self.guard.paused_until(now)
        if until is not None:
            return {"reader": "throttled", "reset_at": iso(until)}
        return {"reader": "ok", "reconcile_seconds": self.guard.reconcile_seconds(now)}

    async def _send(
        self,
        path: str,
        authorization: str,
        payload: Mapping[str, Any] | None,
        *,
        method: str = "POST",
        params: Mapping[str, str | int] | None = None,
        etag: str | None = None,
        identity: str | None = None,
    ) -> tuple[int, httpx.Headers, bytes]:
        """One request; `identity` is the credential it spends, named on the request so ADR-2032 S0's counter counts
        it there (`github_calls.identified`, the one count of the hub's requests, `hub_meter`)."""
        headers = {
            "Accept": "application/vnd.github+json",
            "Authorization": authorization,
            "User-Agent": USER_AGENT,
            "X-GitHub-Api-Version": API_VERSION,
        }
        if etag is not None:
            headers["If-None-Match"] = etag
        url = f"{self._api_url}{path}"
        body = payload if method == "POST" else None
        try:
            with timing.outbound_call():  # its time counts as an outbound call of the request or job
                async with (
                    asyncio.timeout(TIMEOUT_SECONDS),
                    github_calls.counted(  # every request counted (ADR-2032 S0); the client is as before
                        httpx.AsyncClient(timeout=TIMEOUT_SECONDS, transport=self._transport, follow_redirects=False),
                        github_calls.READER,
                    ) as client,
                    client.stream(
                        method,
                        url,
                        headers=headers,
                        json=body,
                        params=dict(params or {}),
                        extensions=github_calls.identified(identity),
                    ) as response,
                ):
                    answer = await _body(response)
                    github_echo.ECHO.read(response, answer)  # a write's answer, read, to the echo of ADR-2032 S1b
                    return response.status_code, response.headers, answer
        except (TimeoutError, httpx.TimeoutException):
            raise GitHubAppError("timeout") from None
        except httpx.TransportError:
            raise GitHubAppError("unreachable") from None
        except httpx.DecodingError:
            raise GitHubAppError("invalid_answer") from None

    def _app_identity(self) -> str | None:
        """The App's own bucket in the hub's meter (`app:<id>`): every request with the App's JWT, the exchange."""
        return hub_meter.app_identity_of(self._app.app_id)

    def _held(self, resource: str, until: float | None, now: float, *, app: bool = False) -> None:
        """A request held for the quota, measured (`hub_meter`, ADR-1914 section 2a): the installation's, or with `app`
        a request with the App's JWT (the exchange), the App's own bucket."""
        wait = 0.0 if until is None else until - now
        identity = self._app_identity() if app else getattr(self, "meter_identity", None)
        hub_meter.METER.held(identity, resource, lane=hub_meter.READ, seconds=wait)

    def _refusal(
        self, status: int, headers: httpx.Headers, body: bytes, resource: str = hub_meter.CORE, *, app: bool = False
    ) -> GitHubAppError:
        now = self._clock()
        until = _hold_until(status, headers, body, now)
        message = _rest_message(body)
        if until is not None:
            self.guard.hold(until)
            self._held(resource, until, now, app=app)
            return GitHubAppError("rate_limited", status, reset_at=until, message=message)
        return GitHubAppError(_code(status), status, message=message)

    async def _exchange(self) -> _Token:
        now = self._clock()
        path = f"/app/installations/{self._app.installation_id}/access_tokens"
        permissions = self._permissions
        payload = None if permissions is None else {"permissions": dict(permissions)}
        # the App's JWT: the request spends and the answer names the App's own bucket, never the installation's
        identity = self._app_identity()
        status, headers, body = await self._send(path, f"Bearer {app_jwt(self._app, now)}", payload, identity=identity)
        hub_meter.METER.headers(identity, headers, default=hub_meter.CORE, status=status)
        if not 200 <= status < 300:
            raise self._refusal(status, headers, body, app=True)  # a rate limit here is a wait on the App's bucket
        found = _json(body)
        if permissions is not None and _minted(found, permissions, None, now) is None:
            # not exactly the asked token (`github_access._minted`): no installation token, other or missing
            # permissions, no valid expiry - never used or kept, as on every other token path (ADR-1778)
            raise GitHubAppError("invalid_answer", status, message=TOKEN_NOT_AS_ASKED)
        token = found.get("token") if isinstance(found, dict) else None
        expires_at = _instant(found.get("expires_at")) if isinstance(found, dict) else None
        renew_at = (
            None if expires_at is None else min(now + TOKEN_RENEW_SECONDS, expires_at - TOKEN_EXPIRY_MARGIN_SECONDS)
        )
        if not isinstance(token, str) or _TOKEN_RE.fullmatch(token) is None or renew_at is None or renew_at <= now:
            # a token that expires within the margin would be exchanged again on every call
            raise GitHubAppError("invalid_answer", status)
        return _Token(token, renew_at)

    async def token(self) -> str:
        """The installation token, taken or renewed when due; one exchange at a time. A call that waited for the lock
        while another one's exchange was refused with a rate limit sends nothing: it is refused `throttled`."""
        async with self._lock:
            if self._token is None or self._clock() >= self._token.renew_at:
                self._admitted(app=True)  # the refused request would be the exchange, with the App's JWT
                self._token = await self._exchange()
            return self._token.value

    def _admitted(self, resource: str = hub_meter.CORE, *, app: bool = False) -> None:
        """Refuse `throttled` while the guard holds every query (the last check before a request is sent); the refused
        request is measured as held (`hub_meter`) - with `app` (the exchange) in the App's own bucket."""
        now = self._clock()
        if not self.guard.admits(now):
            until = self.guard.paused_until(now)
            self._held(resource, until, now, app=app)
            raise GitHubAppError("throttled", reset_at=until)

    async def _drop(self, failed: str) -> None:
        """Forget the token GitHub refused, under the lock and only if no other call has renewed it meanwhile."""
        async with self._lock:
            if self._token is not None and self._token.value == failed:
                self._token = None

    def _observe(self, headers: httpx.Headers, *, resource: str = hub_meter.CORE, status: int | None = None) -> None:
        """Take the rate headers of an answer into the guard and GitHub's word into the hub's meter (`hub_meter`, none
        of a `401`; the request itself ADR-2032 S0 counts, `_send`)."""
        hub_meter.METER.headers(getattr(self, "meter_identity", None), headers, default=resource, status=status)
        remaining, reset = _int(headers.get("x-ratelimit-remaining")), _int(headers.get("x-ratelimit-reset"))
        self.guard.limit = _int(headers.get("x-ratelimit-limit")) or self.guard.limit
        if remaining is not None and reset is not None:
            self.guard.observe(remaining, _bounded(float(reset), self._clock()))

    def _answer(self, status: int, body: bytes) -> GraphQLAnswer:
        found = _json(body)
        if not isinstance(found, dict):
            raise GitHubAppError("invalid_answer", status)
        now = self._clock()
        data, issues = found.get("data"), _issues(found.get("errors"))
        if isinstance(data, dict):
            rate = _rate(data)
            if rate is not None:
                self.guard.observe(rate[0], _bounded(rate[1], now))
        types = tuple(issue.type for issue in issues)
        if "RATE_LIMITED" in types:
            reset_at = self.guard.reset_at
            until = reset_at if reset_at is not None and reset_at > now else now + HOLD_SECONDS
            self.guard.hold(until)
            self._held(hub_meter.GRAPHQL, until, now)
            raise GitHubAppError("rate_limited", status, reset_at=until, types=types, message=_first_message(issues))
        if isinstance(data, dict):
            return GraphQLAnswer(data, issues)
        if types:
            raise GitHubAppError(_query_code(types), status, types=types, message=_first_message(issues))
        raise GitHubAppError("invalid_answer", status)

    async def graphql(self, query: str, variables: Mapping[str, Any] | None = None) -> GraphQLAnswer:
        """One GraphQL query with the installation token. The guard refuses it `throttled` before any request while
        the budget is paused or held (module docstring)."""
        if "rateLimit" not in query:
            raise ValueError("a query of the reader asks rateLimit { remaining resetAt } (ADR-1137 section 3)")
        if READY in re.sub(r"\s+", "", query).casefold():
            raise ValueError("the reader never takes a pull request out of draft (ADR-1298)")
        self._scoped(repo_of_variables(variables))
        self._admitted(hub_meter.GRAPHQL)
        token = await self.token()
        self._admitted(hub_meter.GRAPHQL)  # another call may have met a rate limit while this one waited
        payload = {"query": query, "variables": dict(variables or {})}
        identity = getattr(self, "meter_identity", None)
        status, headers, body = await self._send("/graphql", f"Bearer {token}", payload, identity=identity)
        self._observe(headers, resource=hub_meter.GRAPHQL, status=status)
        if not 200 <= status < 300:
            if status == 401:
                await self._drop(token)
            raise self._refusal(status, headers, body, hub_meter.GRAPHQL)
        return self._answer(status, body)

    async def rest(self, path: str, params: Mapping[str, str | int] | None = None, *, keep: bool = True) -> RestAnswer:
        """One `GET` of GitHub's REST API with the installation token (ADR-1316 P5: the facts of auto-merge), as a
        conditional request: the answer of the same address and query read before is sent back with its ETag
        (`If-None-Match`), and GitHub's `304` - which counts against no budget - answers from the kept body (`etags`,
        at most `ETAGS_MAX` addresses and `ETAGS_MAX_BYTES` bytes, the oldest dropped first, `KeptAnswers`). The
        guard refuses it `throttled` before any request while the budget is paused or held, like `graphql`; every other
        status than `200` and `304` is the `GitHubAppError` of `_refusal` (a rate limit holds the reader), a body that
        is no JSON `invalid_answer`.
        `keep` false reads without the ETag and keeps nothing of the answer: an answer that carries code (a comparison's
        patches, ADR-1468) never stays in the process beyond its caller (E-67), so every address of `carries_code`
        reads as with `keep` false whatever the caller asks."""
        if not path.startswith("/") or "?" in path:
            raise ValueError("a REST path of the reader starts with / and carries no query")
        keep = keep and not carries_code(path)
        self._scoped(repo_of_path(path))
        self._admitted()
        token = await self.token()
        self._admitted()
        key = (path, tuple(sorted((name, str(value)) for name, value in (params or {}).items())))
        kept = self.etags.get(key) if keep else None
        status, headers, body = await self._send(
            path,
            f"Bearer {token}",
            None,
            method="GET",
            params=params,
            etag=None if kept is None else kept[0],
            identity=getattr(self, "meter_identity", None),
        )
        self._observe(headers, status=status)
        if status == 304 and kept is not None:
            self.etags.move_to_end(key)
            return RestAnswer(kept[1], kept[2], cached=True)
        if status != 200:
            if status == 401:
                await self._drop(token)
            raise self._refusal(status, headers, body)
        data = _json(body)
        if data is None and body.strip() != b"null":
            raise GitHubAppError("invalid_answer", status)
        link = headers.get("link") or ""
        etag = headers.get("etag")
        if etag is not None and keep:
            self.etags.keep(key, (etag, data, link), len(body), ETAGS_MAX, ETAGS_MAX_BYTES)
        return RestAnswer(data, link)


@dataclass(frozen=True)
class RestAnswer:
    """A REST answer of `GitHubApp.rest`: its JSON (`data`), GitHub's `Link` header (empty without one, for the
    pages of a list) and whether it came from the ETag cache (`cached`)."""

    data: Any
    link: str = ""
    cached: bool = False

    @property
    def has_next(self) -> bool:
        """GitHub's `Link` header names a next page."""
        return 'rel="next"' in self.link


def reader_status(app: GitHubApp | None) -> dict[str, Any]:
    """The reader's state of every answer: `not_configured` without the App's variables (ADR-1137 section 2)."""
    return {"reader": "not_configured"} if app is None else app.status()
