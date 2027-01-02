"""The core pull reader on the one GitHub App of DFX Agent (ADR-1759 section 7, ADR-1137 section 2).

`ReaderApp` is the client of the job `pulls.read` (`agent_hub.pulls.reader.reader_of`) once the hub holds its key of
App 6080269 (`AGENT_HUB_DFX_APP_*`): it answers exactly what the reader App's client (`pulls.github_app.GitHubApp`)
answers - `guard`, `status`, `graphql` and `rest` - so the reader, the facts of auto-merge, the coordinator's carry and
scope, the glance and the central builds read through it unchanged. Every read goes through the provider's role
`reader` and its one operation `pulls.read`: a token per repository with metadata, contents, pull requests,
checks, statuses, actions and issues at read, nothing else. Issues at read is for the reconciliation's count of open
issues (`issues(states: OPEN) { totalCount }`, ADR-1137 section 3): without it GitHub refuses that field of a private
repository (`FORBIDDEN`), which nulls the whole `repository` and leaves the repository `forbidden` with no facts; a
public repository's issues are readable without it, so only private repositories showed the refusal.
One read alone goes through another operation: whether Actions is on in a repository (`actions_enabled`,
`actions.settings`), since GitHub asks the permission administration at read for it and no other read may hold that.

- The repository of a read is named by the read itself: a GraphQL query by its variables `owner` and `name` (every
  query of the reader has them), a REST read by its path `/repos/{owner}/{name}/...`. A read without one or of a
  repository outside the installation's account is refused before any request, and one of a repository not
  selected for the installation by GitHub's token exchange (`forbidden`, with the provider's code
  as GitHub's message, which the reader records on the repository as it records every refused read). Which
  repositories the reader reads is its inventory (`core_repos.json`); which it may read is decided by the
  installation's selection on GitHub (ADR-1759 sections 1 and 3).
- A branch name with `/` comes percent-encoded (`release%2F1.2`, the central builds' head read and the coordinator's
  compares): exactly `%2F` after `/repos/{owner}/{name}` becomes `/` again, which GitHub takes; every other escape, an
  empty segment and an encoded slash in the repository's name stay refused (`path_refused`).
- The rate guard is the provider's one guard of the installation, shared with every other operation of the App; the
  provider measures its requests and holds in the hub's meter (`agent_hub.github_budgets.hub_meter`), and a GraphQL
  rate limit this client reads from an answer is measured here.
- A repository of a further installation (ADR-2842) is read under that installation's own guard and meter. A hold there
  is `unavailable` with the provider's code as the message, never `throttled` or `rate_limited`: these end a pass of
  the reader and of every job that reads with it, and the other account's repositories are not held; the
  state of its own repositories names the hold (`guard_on`).
- A REST read is conditional as before (`If-None-Match`, at most `ETAGS_MAX` kept answers of at most `ETAGS_MAX_BYTES`
  bytes together, `github_app.KeptAnswers`; `keep` false keeps nothing, E-67); GraphQL keeps the reader's rules
  (`rateLimit` asked, never `markPullRequestReadyForReview`) and the provider adds its own (no mutation at all for the
  role `reader`).
- Every refusal of the provider becomes the `GitHubAppError` the reader knows: its code where the reader has it
  (`throttled`, `rate_limited`, `unauthorized`, `timeout`, `unreachable`, `unavailable`, `invalid_answer`, `forbidden`,
  `not_found`), else `forbidden` with `dfx_app <code>` as the message; never a key or a token.
- The provider's calls are synchronous and run on the reader's own event loop, which serves only the job `pulls.read`
  in its own worker thread, one pass at a time; so no other loop waits for them, no extra thread is started, and none
  runs inside an Agent API request (ADR-1191).
- Only the client of the job `pulls.ready` (`agent_hub.pulls.ready`, `parallel`) sends its calls on the threads of
  `_threads`, at most `PARALLEL` at a time, so the reads of one build of the facts run beside each other: the provider
  is thread-safe, and what this client keeps itself (the ETags, the guard's readings of a GraphQL answer) is still
  touched on its own event loop alone.

The reader App of ADR-1137 and this client are never configured together: the hub refuses to start with both
(`agent_hub.dfx_app.credentials`, no parallel credentials).
"""

from __future__ import annotations

import asyncio
import contextvars
import re
import threading
import time
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from typing import Any, ClassVar, TypeVar

from agent_hub.dfx_app.identity import SETTINGS
from agent_hub.dfx_app.provider import Answer, DfxAppError, DfxAppProvider, RoleView
from agent_hub.github_budgets.hub_meter import GRAPHQL
from agent_hub.pulls import etag_figures
from agent_hub.pulls.github_app import (
    ETAGS_MAX,
    ETAGS_MAX_BYTES,
    READY,
    GitHubApp,
    GitHubAppError,
    GraphQLAnswer,
    KeptAnswers,
    RateGuard,
    RestAnswer,
    _bounded,
    _code,
    _first_message,
    _issues,
    _query_code,
    _rate,
    carries_code,
    iso,
)

OPERATION = "pulls.read"
ROLE = "reader"
PASSED = frozenset(
    {
        "throttled",
        "rate_limited",
        "unauthorized",
        "timeout",
        "unreachable",
        "unavailable",
        "invalid_answer",
        "forbidden",
        "not_found",
    }
)
"""The provider's codes the reader knows as they are; every other one is `forbidden` with its code as the message."""
_REPO_PATH_RE = re.compile(r"/repos/([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+)(?:/.*)?")
_ENCODED_SLASH_RE = re.compile(r"%2[Ff]")
HOLDING = frozenset({"throttled", "rate_limited"})
"""The codes of a hold, which end a pass of the reader; of a further installation never passed on (module docstring)."""
_T = TypeVar("_T")


PARALLEL = 12
"""The requests of the clients made with `parallel` that run at once: about the independent reads of one build."""
_THREADS: dict[str, ThreadPoolExecutor] = {}
_THREADS_LOCK = threading.Lock()


def _threads() -> ThreadPoolExecutor:
    """The threads of the parallel clients of this process, made at the first call."""
    with _THREADS_LOCK:
        found = _THREADS.get("reads")
        if found is None:
            found = _THREADS["reads"] = ThreadPoolExecutor(max_workers=PARALLEL, thread_name_prefix="agent-hub-read")
        return found


def _mapped(error: DfxAppError, further: bool = False) -> GitHubAppError:
    if further and error.code in HOLDING:
        return GitHubAppError("unavailable", error.status, reset_at=error.reset_at, message=f"dfx_app {error.code}")
    if error.code in PASSED:
        return GitHubAppError(error.code, error.status, reset_at=error.reset_at, message=error.message)
    return GitHubAppError("forbidden", error.status, message=f"dfx_app {error.code}")


class ReaderApp(GitHubApp):
    """The reader's client over the provider's role `reader` (module docstring). It holds no key and no token."""

    concurrent_reads: ClassVar[bool] = False
    """The provider's calls are synchronous on the reader's loop (module docstring): requests never run beside each
    other here, so the facts of auto-merge are built one at a time (`agent_hub.automerge.hubfacts.at_once`)."""

    def __init__(
        self, provider: DfxAppProvider, *, clock: Callable[[], float] = time.time, parallel: bool = False
    ) -> None:
        # GitHubApp.__init__ is not called: this client holds no credentials and mints nothing itself
        self._provider = provider
        self._view: RoleView = provider.role(ROLE)
        self._clock = clock
        self._parallel = parallel
        """Whether its calls run on the threads of `_threads` (module docstring)."""
        self.guard = provider.guard
        self.meter_identity = getattr(provider, "meter_identity", None)
        """The provider's installation in the hub's meter: its requests are measured by the provider's client, a
        GraphQL rate limit of an answer here (`_parsed`, `GitHubApp._held`)."""
        self.etags = KeptAnswers(etag_figures.OTHER)

    def __repr__(self) -> str:
        return f"ReaderApp(app_id={self._provider.identity.app_id}, operation={OPERATION!r})"

    def status(self) -> dict[str, Any]:
        now = self._clock()
        until = self.guard.paused_until(now)
        if until is not None:
            return {"reader": "throttled", "reset_at": iso(until)}
        return {"reader": "ok", "reconcile_seconds": self.guard.reconcile_seconds(now)}

    async def token(self) -> str:
        raise GitHubAppError("forbidden", message="dfx_app token_refused")  # no raw token leaves the provider

    async def actions_enabled(self, repo: str) -> bool:
        """Whether GitHub Actions is on in `repo`, by GitHub's own word (`enabled` of
        `GET /repos/{owner}/{name}/actions/permissions`): the one read of the operation `SETTINGS`
        (ADR-1759 section 3, amended on 2027-01-02)."""
        path = f"/repos/{repo}/actions/permissions"
        answer = await self._call(repo, lambda client: client.request("GET", path), operation=SETTINGS)
        if answer.status != 200:
            raise self._refused(answer)
        enabled = answer.data.get("enabled") if isinstance(answer.data, dict) else None
        if not isinstance(enabled, bool):
            raise GitHubAppError("invalid_answer", answer.status)
        return enabled

    async def _call(self, repo: str, use: Callable[[Any], _T], *, operation: str = OPERATION) -> _T:
        def run() -> _T:
            client = self._view.client(operation, repo, tenant=self._provider.tenant)
            return use(client)

        try:
            if self._parallel:
                return await asyncio.get_running_loop().run_in_executor(_threads(), contextvars.copy_context().run, run)
            await asyncio.sleep(0)
            return run()
        except DfxAppError as error:
            raise _mapped(error, self._further(repo) is not None) from None

    def _further(self, repo: str) -> int | None:
        """The further installation that reads `repo`, from memory; None for the provider's own."""
        found = self._provider.further_on(repo.partition("/")[0])
        return None if found is None else found.installation_id

    def guard_on(self, repo: str) -> RateGuard:
        """The guard of the installation that reads `repo`, from memory (`DfxAppProvider.guard_of`)."""
        return self._provider.guard_of(self._further(repo))

    def _refused(self, answer: Answer) -> GitHubAppError:
        return GitHubAppError(_code(answer.status), answer.status, message=answer.message)

    async def graphql(self, query: str, variables: Mapping[str, Any] | None = None) -> GraphQLAnswer:
        if "rateLimit" not in query:
            raise ValueError("a query of the reader asks rateLimit { remaining resetAt } (ADR-1137 section 3)")
        if READY in re.sub(r"\s+", "", query).casefold():
            raise ValueError("the reader never takes a pull request out of draft (ADR-1298)")
        found = dict(variables or {})
        owner, name = found.get("owner"), found.get("name")
        if not isinstance(owner, str) or not isinstance(name, str):
            raise GitHubAppError("forbidden", message="dfx_app repo_outside_scope")
        answer = await self._call(f"{owner}/{name}", lambda client: client.graphql(query, found))
        if not 200 <= answer.status < 300:
            raise self._refused(answer)
        return self._parsed(answer, self._further(f"{owner}/{name}"))

    def _parsed(self, answer: Answer, further: int | None = None) -> GraphQLAnswer:
        """The answer of the query, its rate read into the guard of the installation that read it (`further`, None for
        the provider's own), as one of the GraphQL quota."""
        guard = self.guard if further is None else self._provider.guard_of(further)
        found = answer.data
        if not isinstance(found, dict):
            raise GitHubAppError("invalid_answer", answer.status)
        now = self._clock()
        data, issues = found.get("data"), _issues(found.get("errors"))
        if isinstance(data, dict):
            rate = _rate(data)
            if rate is not None:
                guard.observe(rate[0], _bounded(rate[1], now), GRAPHQL, now=now)
        types = tuple(issue.type for issue in issues)
        if "RATE_LIMITED" in types:
            until = guard.spent_until(now)
            guard.hold(until)
            if further is not None:
                self._provider.held(GRAPHQL, until, now, installation=further)
                limited = DfxAppError("rate_limited", answer.status, reset_at=until)
                raise _mapped(limited, further=True)
            self._held(GRAPHQL, until, now)
            raise GitHubAppError(
                "rate_limited", answer.status, reset_at=until, types=types, message=_first_message(issues)
            )
        if isinstance(data, dict):
            return GraphQLAnswer(data, issues)
        if types:
            raise GitHubAppError(_query_code(types), answer.status, types=types, message=_first_message(issues))
        raise GitHubAppError("invalid_answer", answer.status)

    async def rest(self, path: str, params: Mapping[str, str | int] | None = None, *, keep: bool = True) -> RestAnswer:
        if not path.startswith("/") or "?" in path:
            raise ValueError("a REST path of the reader starts with / and carries no query")
        match = _REPO_PATH_RE.fullmatch(path)
        if match is None:
            raise GitHubAppError("forbidden", message="dfx_app path_refused")
        keep = keep and not carries_code(path)  # no copy of code stays beyond its caller (E-67, `carries_code`)
        # A branch name with `/` reaches the reader percent-encoded (`release%2F1.2`, the central builds' head read
        # and the coordinator's compares); GitHub takes the literal slash there, and the provider refuses every `%`.
        # Only `%2F` after the repository is turned back, so it never names another repository; any other escape
        # stays and is refused by the provider (`path_refused`).
        prefix = f"/repos/{match.group(1)}/{match.group(2)}"
        sent = prefix + _ENCODED_SLASH_RE.sub("/", path[len(prefix) :])
        key = (path, tuple(sorted((name, str(value)) for name, value in (params or {}).items())))
        kept = self.etags.get(key) if keep else None
        etag = None if kept is None else kept[0]
        dropped = self.etags.dropped(key) if keep else None
        answer = await self._call(
            f"{match.group(1)}/{match.group(2)}",
            lambda client: client.request("GET", sent, params=params, etag=etag),
        )
        self.etags.missed(dropped)
        if answer.status == 304 and kept is not None:
            self.etags.move_to_end(key)
            return RestAnswer(kept[1], kept[2], cached=True)
        if answer.status != 200:
            raise self._refused(answer)
        if not answer.json:
            raise GitHubAppError("invalid_answer", answer.status)
        if answer.etag and keep:
            self.etags.keep(key, (answer.etag, answer.data, answer.link), answer.size, ETAGS_MAX, ETAGS_MAX_BYTES)
        return RestAnswer(answer.data, answer.link)


_BRANCH_RE = re.compile(r"/repos/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+/branches/[^/?#]+")
"""The one read of `HeadReaderApp`: a branch of a repository (`GET /repos/{owner}/{name}/branches/{branch}`)."""


class HeadReaderApp(ReaderApp):
    """The central builds' branch head read through the head read installation the organization authorized
    (`DfxAppProvider.head_client`, the one operation `heads.read`, ADR-1778 section 9). It reads nothing but
    `GET /repos/{owner}/{name}/branches/{branch}` without parameters, sends no GraphQL and maps every refusal as
    `ReaderApp` does; the provider decides the organization, the installation, its account and its repositories."""

    @property
    def provider(self) -> DfxAppProvider:
        return self._provider

    def covers(self, repo: str) -> bool:
        """Whether the verified head read installation reaches `repo`, from memory (no request)."""
        return self._provider.head_read_covers(repo)

    def guard_on(self, repo: str) -> RateGuard:
        """The guard of the head read installation, which makes every read of this client."""
        return self._provider.head_guard()

    def installation(self) -> tuple[int, int] | None:
        """The verified head read installation and its account's ID, from memory (no request)."""
        return self._provider.head_read_installation()

    async def graphql(self, query: str, variables: Mapping[str, Any] | None = None) -> GraphQLAnswer:
        raise GitHubAppError("forbidden", message="dfx_app graphql_refused")

    async def rest(self, path: str, params: Mapping[str, str | int] | None = None, *, keep: bool = True) -> RestAnswer:
        if params or _BRANCH_RE.fullmatch(path) is None:
            raise GitHubAppError("forbidden", message="dfx_app path_refused")
        return await super().rest(path, None, keep=keep)

    async def actions_enabled(self, repo: str) -> bool:
        raise GitHubAppError("forbidden", message="dfx_app path_refused")

    async def _call(self, repo: str, use: Callable[[Any], _T], *, operation: str = OPERATION) -> _T:
        def run() -> _T:
            client = self._provider.head_client(repo, tenant=self._provider.tenant)
            return use(client)

        try:
            await asyncio.sleep(0)
            return run()
        except DfxAppError as error:
            raise _mapped(error) from None
