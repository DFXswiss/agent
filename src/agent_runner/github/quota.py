"""The request quota of GitHub accounts in the runner (HOT-52, ADR of HOT-52).

GitHub counts every REST request of an account against 5 000 per hour (`core`), GraphQL apart (`graphql`). On
2026-12-01 every session of the device worked through one account and its `core` quota was used up within the hour:
every GitHub step of every task failed. This module measures what uses the quota, keeps what GitHub already sent so it
is never asked twice, and tells the pipeline how long a step has to wait.

**Budgets** (`Budget`, one per account and resource in `client.RateGate`): limit, remaining and reset as GitHub's last
answer of that resource named them (`x-ratelimit-limit`, `-remaining`, `-reset`, `-resource`), and `blocked_until` while
the resource is used up. A budget is `low` below `RESERVE_SHARE` (20 %) of its limit: background work (the branch
keeper) waits then, so steps a person waits for keep the rest.

**Meter** (`Meter`, one per daemon): every request by the type of work that made it (`CALLER`: the operation type, or
`keeper`, else `other`), its endpoint (`endpoint_of`: the path with names, numbers and SHAs replaced, a bounded set) and
its outcome - `counted` (GitHub counted it), `not_modified` (a conditional request answered `304`, which GitHub does
not count) or `cached` (answered from `ResponseCache` without a request) - and the counted requests per session. The
monitoring textfile shows them (`agent_runner_github_requests_total`, `agent_runner_github_session_requests_total`,
`agent_runner_github_rate_remaining`, `agent_runner_github_rate_limit`,
`agent_runner_github_rate_reset_timestamp_seconds`).

**Response cache** (`ResponseCache`, one per daemon, at most `CACHE_BYTES`, least recently used out first): the answers
of `GET` requests by token and URL. An answer of an object named by its SHA (`git/blobs`, `git/trees`, `git/commits`,
`commits/<sha>`) never changes and is answered from the cache without a request; any other answer with an `ETag` is
asked again with `If-None-Match`, and GitHub's `304` (not counted) is answered with the cached data. The key is a
digest of the token, never the token, so an answer is only ever given to the token GitHub gave it to.

**Notes** (`NOTE`): the pipeline sets a fresh `Note` around a pre-check and an executor; the client writes into it how
long the account's quota stays used up whenever it refuses or GitHub refuses a request for the rate limit (`noted`).
The pipeline then holds the operation until the reset instead of failing it (`operations.pipeline`). A request that
found GitHub unreachable or answering with a server error marks the note `transient` (`unavailable`): a pre-check that
failed on it is held and checked again shortly instead of being rejected.
"""

from __future__ import annotations

import hashlib
import re
from collections import OrderedDict
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any

RESERVE_SHARE = 0.2
"""Below this share of its limit a budget is `low` (alarm, background work waits)."""
CACHE_BYTES = 256 * 1024 * 1024
CACHE_ENTRY_BYTES = 32 * 1024 * 1024
SESSIONS_KEPT = 2000
"""Sessions the meter keeps counts of (the oldest are dropped beyond)."""
OUTCOMES = ("counted", "not_modified", "cached")
RESOURCES = ("core", "graphql", "search", "code_search")
SHA_RE = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_IMMUTABLE_RE = re.compile(r"^/repos/[^/]+/[^/]+/(git/(blobs|trees|commits)|commits)/(?:[0-9a-f]{40}|[0-9a-f]{64})$")
_REPO_RE = re.compile(r"^/repos/[^/]+/[^/]+")
WORDS = frozenset(
    {
        "blobs",
        "branches",
        "check-runs",
        "comments",
        "commits",
        "compare",
        "files",
        "forks",
        "git",
        "graphql",
        "heads",
        "installations",
        "issues",
        "merge",
        "merge-upstream",
        "pulls",
        "ref",
        "refs",
        "repos",
        "repositories",
        "reviews",
        "ssh_signing_keys",
        "status",
        "statuses",
        "tarball",
        "trees",
        "user",
    }
)
"""Path segments the endpoint keeps; every other segment is a name, number or SHA (`*`)."""


def endpoint_of(method: str, path: str) -> str:
    """`METHOD /repos/{r}/git/blobs/*`: the path of a request with the repository and every segment outside `WORDS`
    replaced, so the meter's labels stay a small, fixed set and never carry a name."""
    rest = _REPO_RE.sub("", path, count=1)
    prefix = "/repos/{r}" if rest != path else ""
    parts = [part if part in WORDS else "*" for part in rest.split("/") if part]
    return f"{method} {prefix}{'/' if parts else ''}{'/'.join(parts)}" if prefix or parts else f"{method} /"


def immutable(method: str, path: str, params: Mapping[str, Any] | None) -> bool:
    """A `GET` of an object named by its SHA (module docstring); `recursive` is the only query it may carry."""
    return method == "GET" and bool(_IMMUTABLE_RE.match(path)) and set(params or {}) <= {"recursive"}


def token_key(token: str | None) -> str:
    """The digest that stands for a token in the cache (never the token itself)."""
    return "" if token is None else hashlib.sha256(token.encode("utf-8")).hexdigest()


@dataclass
class Budget:
    """GitHub's last word on one resource of one account (module docstring)."""

    limit: int | None = None
    remaining: int | None = None
    reset: float | None = None
    blocked_until: float = 0.0

    def low(self, now: float) -> bool:
        """Below the reserve, or used up until a time that has not passed."""
        if self.blocked_until > now:
            return True
        if self.limit is None or self.remaining is None or self.limit <= 0:
            return False
        if self.reset is not None and self.reset <= now:
            return False  # the window GitHub named has ended: the quota is full again
        return self.remaining < self.limit * RESERVE_SHARE


@dataclass
class Note:
    """How many seconds from the time it was noted a quota of the running step's account stays used up (`noted`; the
    longest wait noted). Seconds, not a time: the pipeline's clock need not be the client's. `transient`: a request
    of the step found GitHub unreachable or answering with a server error (`unavailable`), which a later try may not
    meet (after a quota's reset many waiting steps ask GitHub at once)."""

    seconds: float | None = None
    transient: bool = False


NOTE: ContextVar[Note | None] = ContextVar("github_quota_note", default=None)
CALLER: ContextVar[tuple[str, str | None]] = ContextVar("github_caller", default=("other", None))
"""The type of work and the session of the requests that follow (operation type, `keeper`, `other`)."""


def noted(seconds: float) -> None:
    """Write a wait of `seconds` into the running step's note (when there is one)."""
    note = NOTE.get()
    if note is not None:
        note.seconds = seconds if note.seconds is None else max(note.seconds, seconds)


def unavailable() -> None:
    """Mark the running step's note: GitHub did not answer a request properly (`Note.transient`)."""
    note = NOTE.get()
    if note is not None:
        note.transient = True


@dataclass
class Meter:
    """Requests by type of work, endpoint and outcome, and the counted requests per session (module docstring)."""

    calls: dict[tuple[str, str, str], int] = field(default_factory=dict)
    sessions: OrderedDict[str, int] = field(default_factory=OrderedDict)

    def count(self, endpoint: str, outcome: str) -> None:
        kind, session = CALLER.get()
        key = (kind, endpoint, outcome)
        self.calls[key] = self.calls.get(key, 0) + 1
        if outcome != "counted" or session is None:
            return
        self.sessions[session] = self.sessions.pop(session, 0) + 1
        while len(self.sessions) > SESSIONS_KEPT:
            self.sessions.popitem(last=False)


@dataclass(frozen=True)
class Sample:
    """What the monitoring textfile shows of GitHub's quota (module docstring): the meter's counts and, per account
    and resource, `(account, resource, limit, remaining, reset)` as GitHub named them last."""

    calls: tuple[tuple[str, str, str, int], ...]
    sessions: tuple[tuple[str, int], ...]
    budgets: tuple[tuple[str, str, int, int, float | None], ...]


def sample(meter: Meter, budgets: Mapping[str, Mapping[str, Budget]]) -> Sample:
    """The `Sample` of a daemon's meter and rate gates (`client.GitHubSettings`); an account is the gate's key
    (`account:<GitHub account ID>`), a budget GitHub never named is left out."""
    found = [
        (account, resource, budget.limit, budget.remaining, budget.reset)
        for account, resources in sorted(budgets.items())
        for resource, budget in sorted(resources.items())
        if budget.limit is not None and budget.remaining is not None
    ]
    return Sample(
        calls=tuple((*key, value) for key, value in sorted(meter.calls.items())),
        sessions=tuple(sorted(meter.sessions.items())),
        budgets=tuple((a, r, int(limit), int(left), reset) for a, r, limit, left, reset in found),
    )


@dataclass(frozen=True)
class Cached:
    """One kept answer: its status, body (parsed anew for every use, so no caller sees another's changes) and headers;
    `etag` None marks an object named by its SHA (answered without a request)."""

    status: int
    raw: bytes
    headers: tuple[tuple[str, str], ...]
    etag: str | None

    @property
    def size(self) -> int:
        return len(self.raw) + sum(len(name) + len(value) for name, value in self.headers)


@dataclass
class ResponseCache:
    """`GET` answers by token digest and URL, at most `limit` bytes (module docstring)."""

    limit: int = CACHE_BYTES
    entries: OrderedDict[tuple[str, str], Cached] = field(default_factory=OrderedDict)
    size: int = 0

    def get(self, key: tuple[str, str]) -> Cached | None:
        found = self.entries.get(key)
        if found is not None:
            self.entries.move_to_end(key)
        return found

    def clear(self) -> None:
        self.entries.clear()
        self.size = 0

    def put(self, key: tuple[str, str], entry: Cached) -> None:
        old = self.entries.pop(key, None)
        if old is not None:
            self.size -= old.size
        if entry.size > min(self.limit, CACHE_ENTRY_BYTES):
            return
        self.entries[key] = entry
        self.size += entry.size
        while self.size > self.limit:
            _, dropped = self.entries.popitem(last=False)
            self.size -= dropped.size
