"""The hub's merge writer (ADR-1660 section 7): the single write of the merge executor, with the one GitHub App of DFX
Agent (the owner's decision of 2026-12-19, superseding a separate merge App of ADR-1316 D-1).

- **Tokens.** The writer holds no key and exchanges no token itself: every call asks the hub's shared credential
  provider (`merging.policy.TokenSource`) for a token limited to exactly the request's repository and
  exactly the operation's permissions, for the organization that asked (the request's `org`; a provider that holds
  another organization's installation refuses) - `READ` (`pull_requests` and `metadata` read) for the reads, `WRITE`
  (`contents` and `pull_requests` write, `metadata` read) for the merge and the merge queue's mutations - never an
  installation-wide token, also not as a fallback. A provider that cannot give exactly that raises `TokenUnavailable`,
  which is `WriterError` with its code: nothing is written. A `401` drops that token at the provider and asks once
  more. No token reaches a device, a session, a work VM, a log line or an answer.
- **The merge.** `PUT /repos/{repo}/pulls/{number}/merge` with `sha` the pinned head and the assessment's method:
  GitHub merges only that head (`409` for a moved head), so the hub never merges what it did not assess. `200` with a
  merge commit is `merged`; a refusal (`403`, `404`, `405`, `409`, `422`) is `refused` with `http_<status>`; a timeout,
  a transport error, a `5xx` or a `403` of GitHub's rate limit (`RATE_LIMITED`) is `unclear`, which the executor never
  writes again blindly. The token is taken before the write: a token the provider does not give raises `WriterError`,
  nothing was written, and the executor puts the request back without an attempt.
- **A base with a merge queue** (ADR-1471): GitHub refuses the direct merge (`405` naming the merge queue); the writer
  then enqueues the pull request with its pinned head (GraphQL `enqueuePullRequest`, `expectedHeadOid`), which is
  `enqueued`; an error of the mutation is `enqueued` too when GitHub's own read then shows the pull request in the
  queue (`queued`), and `refused` (`queue_refused`) when it shows it is not there. Once the mutation was sent, an answer
  that did not come (a timeout, a `5xx`, the rate limit, a read that failed) is `enqueued` with the code `unclear`:
  GitHub may hold it, so the executor looks at it as at every enqueued request. `queued` reads whether the pull request
  waits in its base's queue, `dequeue` takes it out (`dequeuePullRequest`) - the executor does that before it ends an
  enqueued request in any way but `merged` (`executor`), so a cancel, a revoke or a freeze holds.
- **The coordinator's process writes** (owner decision of 2026-12-21, ADR-1316 D-1 as extended, ADR-1417 section 6):
  `comment` posts a comment on the pull request (`POST /repos/{repo}/issues/{number}/comments`) and `label` adds one
  label (`POST /repos/{repo}/issues/{number}/labels`, never a replacement or a removal), each with `PULL_WRITE`
  (`pull_requests` write, `metadata` read; the writer's operation `pull.write` of `dfx_app.json`), only inside the
  organization's scope and only for what a job of the coordinator produced (`agent_hub.coordinator.writes`). `201` or
  `200` is `posted` / `labelled`; a refusal (`REFUSED`, `410`) is `refused` with `http_<status>`; a timeout, a transport
  error, a `5xx` or the rate limit is `unclear`, which the coordinator never writes again.
- **The read.** `merged_at` answers the merge commit when GitHub says the pull request is merged at the pinned head,
  else None. A failed read raises `WriterError`, which leaves the request to its lease (`executor.run_pass`).

- **The organization's scope** (ADR-1778): the writer acts only for the organization whose installation the provider
  holds and only on the repositories that organization authorized (`access`, `agent_hub.github_access`); a request
  of another organization or outside the scope is refused `not_found` before any token is asked.

Every call is bounded by `TIMEOUT_SECONDS`, well inside `policy.ANSWER_SECONDS`; no redirect is followed.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any

import httpx

from agent_hub.merging.policy import ANSWER_SECONDS, Pinned, TokenSource, TokenUnavailable, Written
from agent_hub.pulls.github_app import API_URL, API_VERSION, TIMEOUT_SECONDS

USER_AGENT = "agent-hub-merge"
READ: Mapping[str, str] = MappingProxyType({"metadata": "read", "pull_requests": "read"})
"""The permissions of the writer's reads (`merged_at`, the merge queue's state)."""
WRITE: Mapping[str, str] = MappingProxyType({"contents": "write", "metadata": "read", "pull_requests": "write"})
"""The permissions of the merge and of the merge queue's mutations (`enqueuePullRequest`, `dequeuePullRequest`)."""
PULL_WRITE: Mapping[str, str] = MappingProxyType({"metadata": "read", "pull_requests": "write"})
"""The permissions of the coordinator's comment and label (`comment`, `label`): no `contents`, so no ref moves."""
COMMENT_MAX = 65_536
"""GitHub's limit of a comment body, in characters; a longer one is refused before any call (`too_long`)."""
BASE_MOVED = "base branch was modified"
"""The words of GitHub's refusal of a merge whose base moved meanwhile: a second try may pass, so it is unclear."""
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
REFUSED = frozenset({403, 404, 405, 409, 422})
"""The answers of the merge call that are GitHub's refusal of exactly this merge."""
QUEUE = "merge queue"
"""The words of GitHub's refusal of a direct merge on a base that requires the merge queue (ADR-1471)."""
RATE_LIMITED = "RATE_LIMITED"
"""GitHub's GraphQL error type of its rate limit."""
NOT_FOUND = "NOT_FOUND"
"""GitHub's GraphQL error type of an object it does not know (`_pull`: the only error that means \"unknown\")."""
_PULL = (
    "query($owner: String!, $name: String!, $number: Int!)"
    " { repository(owner: $owner, name: $name) { pullRequest(number: $number) { id mergeQueueEntry { id } } } }"
)
_ENQUEUE = (
    "mutation($id: ID!, $head: GitObjectID!) { enqueuePullRequest(input: {pullRequestId: $id, expectedHeadOid: $head})"
    " { mergeQueueEntry { id } } }"
)
_DEQUEUE = "mutation($id: ID!) { dequeuePullRequest(input: {id: $id}) { mergeQueueEntry { id } } }"
SCOPE_REFUSED = "not_found"
"""The code of a request outside the organization's known scope (`AppWriter.access`, ADR-1778): ended for good."""
SCOPE_UNKNOWN = "scope_unknown"
"""The code of a request outside the scope while the scope is not known yet (`AppWriter.known`): put back, never
ended."""

assert TIMEOUT_SECONDS < ANSWER_SECONDS


class WriterError(Exception):
    """A read of the writer failed: its `code` (`http_<status>`, `timeout`, `unreachable`, `invalid_answer`,
    `rate_limited`), never a body, a header or a token."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class AppWriter:
    """The writer of the executor with the one App of DFX Agent through the shared provider (module docstring)."""

    def __init__(
        self,
        tokens: TokenSource,
        *,
        access: Callable[[str, str], bool],
        known: Callable[[], bool] = lambda: True,
        transport: httpx.BaseTransport | None = None,
        api_url: str = API_URL,
    ) -> None:
        self._tokens = tokens
        self._access = access
        """Whether organization `org` may have repository `repo` written through the installation the provider holds
        (`agent_hub.github_access.Scope.permits`, ADR-1778): a request outside it is refused `not_found` before a
        token is asked - its merge `refused`, its reads `WriterError` - so another organization's repository and one
        outside the scope look alike."""
        self._known = known
        """Whether the scope is known (`Scope.known`): GitHub has answered which repositories the installation reaches.
        Before that a request outside `access` is no refusal: its merge and its reads raise `WriterError`
        `scope_unknown`, so the executor puts it back and asks again, and ends nothing for good."""
        self._client = httpx.Client(
            base_url=api_url,
            timeout=TIMEOUT_SECONDS,
            transport=transport,
            follow_redirects=False,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": API_VERSION,
                "User-Agent": USER_AGENT,
            },
        )

    def __repr__(self) -> str:
        return "AppWriter(shared provider)"

    def close(self) -> None:
        """Close the writer's connections, and those of its token source when it has its own (ADR-1778)."""
        self._client.close()
        closing = getattr(self._tokens, "close", None)
        if callable(closing):
            closing()

    def available(self) -> bool:
        """Whether the shared provider can give a token now (`TokenSource.ready`, memory only): while it cannot - no
        key delivered yet, no verified binding, a refusal - the executor claims nothing (`executor.run_pass`), so no
        request is claimed, assessed, put back or audited before the provider is ready."""
        return self._tokens.ready()

    def organizations(self) -> frozenset[str]:
        """The organizations a token can be given for now (`TokenSource.organizations`, memory only): the executor
        claims only their requests (`policy.writable_orgs`), so another organization's request is never claimed."""
        return self._tokens.organizations()

    # --- the token -------------------------------------------------------------------------------------------------

    def _token(self, request: Pinned, scope: Mapping[str, str]) -> str:
        """A token of exactly the request's repository and `scope` from the shared provider, for the organization that
        asked (`request.org`, module docstring)."""
        try:
            return self._tokens.token(request.repo, scope, org=request.org)
        except TokenUnavailable as refused:
            raise WriterError(f"token_{refused.code}") from None

    def _call(
        self, method: str, path: str, request: Pinned, scope: Mapping[str, str], **options: Any
    ) -> httpx.Response:
        """One call with a token of the request's repository and `scope`; a 401 drops that token at the provider and
        asks once more."""
        token = self._token(request, scope)
        answer = self._client.request(method, path, headers={"Authorization": f"token {token}"}, **options)
        if answer.status_code == 401:
            self._tokens.drop(request.repo, scope, token, org=request.org)
            token = self._token(request, scope)
            answer = self._client.request(method, path, headers={"Authorization": f"token {token}"}, **options)
        return answer

    def _read(self, method: str, path: str, request: Pinned) -> httpx.Response:
        """A read: its answer, `WriterError` for a failed call or one other than `200` (a `404` too)."""
        try:
            answer = self._call(method, path, request, READ)
        except httpx.TimeoutException:
            raise WriterError("timeout") from None
        except httpx.TransportError:
            raise WriterError("unreachable") from None
        if answer.status_code != 200:
            raise WriterError(f"http_{answer.status_code}")
        return answer

    # --- the reads -------------------------------------------------------------------------------------------------

    def _permitted(self, request: Pinned) -> bool:
        return self._access(request.org, request.repo)

    def _scoped(self, request: Pinned) -> None:
        """`WriterError` for a request outside the organization's scope (`access`): `not_found` once the scope is
        known, `scope_unknown` before (`known`)."""
        if not self._permitted(request):
            raise WriterError(SCOPE_REFUSED if self._known() else SCOPE_UNKNOWN)

    def merged_at(self, request: Pinned) -> str | None:
        self._scoped(request)
        body = _json(self._read("GET", f"/repos/{request.repo}/pulls/{request.number}", request))
        head = body.get("head")
        head_sha = head.get("sha") if isinstance(head, dict) else None
        sha = body.get("merge_commit_sha")
        if body.get("merged") is True and head_sha == request.head_sha and isinstance(sha, str) and SHA.fullmatch(sha):
            return sha
        return None

    def _graphql(
        self, query: str, variables: dict[str, Any], request: Pinned, scope: Mapping[str, str]
    ) -> dict[str, Any]:
        try:
            answer = self._call("POST", "/graphql", request, scope, json={"query": query, "variables": variables})
        except httpx.TimeoutException:
            raise WriterError("timeout") from None
        except httpx.TransportError:
            raise WriterError("unreachable") from None
        if answer.status_code != 200:
            raise WriterError(f"http_{answer.status_code}")
        found = _json(answer)
        errors = found.get("errors")
        if isinstance(errors, list) and any(
            isinstance(item, dict) and item.get("type") == RATE_LIMITED for item in errors
        ):
            raise WriterError("rate_limited")
        return found

    def _pull(self, request: Pinned) -> tuple[str, str | None] | None:
        """The pull request's node ID and its merge queue entry (None outside the queue); None only for one GitHub
        answers as unknown (`pullRequest` null, with no error or only `NOT_FOUND`). Any other error or a malformed
        answer is `WriterError`: an answer that tells nothing never counts as "not in the queue", so a request GitHub
        may still merge is never settled on it."""
        owner, name = request.repo.split("/", 1)
        found = self._graphql(_PULL, {"owner": owner, "name": name, "number": request.number}, request, READ)
        errors = found.get("errors")
        if errors and not (
            isinstance(errors, list)
            and all(isinstance(item, dict) and item.get("type") == NOT_FOUND for item in errors)
        ):
            raise WriterError("graphql_error")
        data = found.get("data")
        repository = data.get("repository") if isinstance(data, dict) else None
        if not isinstance(repository, dict):
            if errors:
                return None  # the repository itself is not found
            raise WriterError("invalid_answer")
        pull = repository.get("pullRequest")
        if pull is None:
            return None
        ident = pull.get("id") if isinstance(pull, dict) else None
        if not isinstance(ident, str) or not ident:
            raise WriterError("invalid_answer")
        entry = pull.get("mergeQueueEntry")
        queued = entry.get("id") if isinstance(entry, dict) else None
        return ident, queued if isinstance(queued, str) and queued else None

    def queued(self, request: Pinned) -> bool:
        """Whether the pull request waits in its base's merge queue; `WriterError` when GitHub does not tell."""
        self._scoped(request)
        pull = self._pull(request)
        return pull is not None and pull[1] is not None

    def dequeue(self, request: Pinned) -> bool:
        """Take the pull request out of its base's merge queue; True when it no longer waits there (also when it never
        did), False when that is not known (the executor then keeps the request alive) - also while the scope is not
        known. A request outside a known scope raises `WriterError` `not_found`: the hub cannot take it out, and the
        executor settles it (`executor._out_of_queue`)."""
        if not self._permitted(request) and self._known():
            raise WriterError(SCOPE_REFUSED)
        try:
            self._scoped(request)
            pull = self._pull(request)
            if pull is None or pull[1] is None:
                return True
            done = self._graphql(_DEQUEUE, {"id": pull[0]}, request, WRITE)
            if not done.get("errors"):
                return True
            again = self._pull(request)
        except WriterError:
            return False
        return again is None or again[1] is None

    # --- the coordinator's process writes ---------------------------------------------------------------------------

    def comment(self, request: Pinned, body: str) -> Written:
        """Post `body` as a comment on the pull request (module docstring, "The coordinator's process writes")."""
        if not body or len(body) > COMMENT_MAX:
            return Written("refused", code="too_long" if body else "empty")
        return self._pull_write(request, f"/repos/{request.repo}/issues/{request.number}/comments", {"body": body})

    def label(self, request: Pinned, name: str) -> Written:
        """Add the label `name` to the pull request, keeping its other labels (module docstring)."""
        return self._pull_write(request, f"/repos/{request.repo}/issues/{request.number}/labels", {"labels": [name]})

    def _pull_write(self, request: Pinned, path: str, body: dict[str, Any]) -> Written:
        if not self._permitted(request):  # outside the organization's scope: nothing asked (ADR-1778)
            if not self._known():
                raise WriterError(SCOPE_UNKNOWN)
            return Written("refused", code=SCOPE_REFUSED)
        self._token(request, PULL_WRITE)  # a token not given raises before anything is written
        try:
            answer = self._call("POST", path, request, PULL_WRITE, json=body)
        except (httpx.TimeoutException, httpx.TransportError):
            return Written("unclear", code="timeout")
        status = answer.status_code
        if status in (200, 201):
            return Written("labelled" if path.endswith("/labels") else "posted")
        if status == 403 and _rate_limited(answer):
            return Written("unclear", code="rate_limited")
        return Written("refused" if status in REFUSED or status == 410 else "unclear", code=f"http_{status}")

    # --- the write -------------------------------------------------------------------------------------------------

    def merge(self, request: Pinned, method: str) -> Written:
        if not self._permitted(request):  # outside the organization's scope: nothing asked (ADR-1778)
            if not self._known():  # not known yet: no refusal, the executor puts it back unwritten
                raise WriterError(SCOPE_UNKNOWN)
            return Written("refused", code=SCOPE_REFUSED)
        return self._merge(request, method)

    def _merge(self, request: Pinned, method: str) -> Written:
        self._token(request, WRITE)  # a token not given raises before anything is written (module docstring)
        try:
            answer = self._call(
                "PUT",
                f"/repos/{request.repo}/pulls/{request.number}/merge",
                request,
                WRITE,
                json={"sha": request.head_sha, "merge_method": method},
            )
        except (httpx.TimeoutException, httpx.TransportError):
            return Written("unclear", code="timeout")
        status = answer.status_code
        if status == 200:
            sha = _json_or_empty(answer).get("sha")
            ok = isinstance(sha, str) and SHA.fullmatch(sha) is not None
            return Written("merged", merge_sha=str(sha)) if ok else Written("unclear", code="invalid_answer")
        if status == 405 and QUEUE in str(_json_or_empty(answer).get("message", "")).lower():
            return self._enqueue(request)
        if status == 403 and _rate_limited(answer):
            return Written("unclear", code="rate_limited")
        if status in (405, 409) and BASE_MOVED in str(_json_or_empty(answer).get("message", "")).lower():
            return Written("unclear", code="base_moved")
        return Written("refused" if status in REFUSED else "unclear", code=f"http_{status}")

    def _enqueue(self, request: Pinned) -> Written:
        try:
            pull = self._pull(request)
        except WriterError as error:
            return Written("unclear", code=error.code)  # nothing was sent yet
        if pull is None:
            return Written("refused", code="queue_pull_unknown")
        return Written("enqueued") if pull[1] is not None else self._send(request, pull[0])

    def _send(self, request: Pinned, ident: str) -> Written:
        """The enqueue mutation of a pull request that is not in the queue yet (`_enqueue`)."""
        try:
            done = self._graphql(_ENQUEUE, {"id": ident, "head": request.head_sha}, request, WRITE)
            again = self._pull(request) if done.get("errors") else (ident, "sent")
        except WriterError:
            return Written("enqueued", code="unclear")  # sent: GitHub may hold it (module docstring)
        if again is not None and again[1] is not None:
            return Written("enqueued")
        return Written("refused", code="queue_refused")


def _rate_limited(answer: httpx.Response) -> bool:
    """A `403` of GitHub's primary or secondary rate limit, which refuses nothing about the merge."""
    return answer.headers.get("x-ratelimit-remaining") == "0" or "retry-after" in answer.headers


def _json(answer: httpx.Response) -> dict[str, Any]:
    try:
        body = answer.json()
    except ValueError:
        raise WriterError("invalid_answer") from None
    if not isinstance(body, dict):
        raise WriterError("invalid_answer")
    return body


def _json_or_empty(answer: httpx.Response) -> dict[str, Any]:
    try:
        return _json(answer)
    except WriterError:
        return {}
