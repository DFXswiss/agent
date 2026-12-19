"""The hub's own merge writer (ADR-1660 section 7, ADR-1316 D-1 as the owner decided it on 2026-12-18): the single
write of the merge executor, with the hub's own GitHub App that merges (`AGENT_HUB_MERGE_APP_*`,
`agent_hub.config.HubConfig.merge_app`).

- **Where the key lives.** The App's private key is read at the hub's start and stays in this process; an installation
  token is exchanged for each hour (`POST /app/installations/{id}/access_tokens`, signed with
  `pulls.github_app.app_jwt`, the reader's own signing), kept in memory only and dropped on a 401. No token reaches a
  device, a session, a work VM, a log line or an answer. The reader's client (`pulls.github_app.GitHubApp`) stays
  read-only and keeps its own installation, rate guard and token; this writer shares only its signing and constants.
- **The merge.** `PUT /repos/{repo}/pulls/{number}/merge` with `sha` the pinned head and the assessment's method:
  GitHub merges only that head (`409` for a moved head), so the hub never merges what it did not assess. `200` with a
  merge commit is `merged`; a refusal (`403`, `404`, `405`, `409`, `422`) is `refused` with `http_<status>`; a timeout,
  a transport error, a `5xx` or a `403` of GitHub's rate limit (`RATE_LIMITED`) is `unclear`, which the executor never
  writes again blindly. The token is taken before the write: a failed exchange raises `WriterError`, nothing was
  written, and the executor puts the request back without an attempt.
- **A base with a merge queue** (ADR-1471): GitHub refuses the direct merge (`405` naming the merge queue); the writer
  then enqueues the pull request with its pinned head (GraphQL `enqueuePullRequest`, `expectedHeadOid`), which is
  `enqueued`; an error of the mutation is `enqueued` too when GitHub's own read then shows the pull request in the
  queue (`queued`), and `refused` (`queue_refused`) when it shows it is not there. Once the mutation was sent, an answer
  that did not come (a timeout, a `5xx`, the rate limit, a read that failed) is `enqueued` with the code `unclear`:
  GitHub may hold it, so the executor looks at it as at every enqueued request. `queued` reads whether the pull request
  waits in its base's queue, `dequeue` takes it out (`dequeuePullRequest`) - the executor does that before it ends an
  enqueued request in any way but `merged` (`executor`), so a cancel, a revoke or a freeze holds.
- **The read.** `merged_at` answers the merge commit when GitHub says the pull request is merged at the pinned head,
  else None. A failed read raises `WriterError`, which leaves the request to its lease (`executor.run_pass`).

Every call is bounded by `TIMEOUT_SECONDS`, well inside `policy.ANSWER_SECONDS`; no redirect is followed.
"""

from __future__ import annotations

import calendar
import re
import time
from collections.abc import Callable
from typing import Any

import httpx

from agent_hub.merging.policy import ANSWER_SECONDS, Pinned, Written
from agent_hub.pulls.github_app import (
    API_URL,
    API_VERSION,
    TIMEOUT_SECONDS,
    TOKEN_EXPIRY_MARGIN_SECONDS,
    TOKEN_RENEW_SECONDS,
    AppCredentials,
    app_jwt,
)

USER_AGENT = "agent-hub-merge"
TOKEN_MARGIN_SECONDS = TOKEN_EXPIRY_MARGIN_SECONDS
"""The bound of one call (`TIMEOUT_SECONDS`, below `policy.ANSWER_SECONDS`) and the renewal of a token are the
reader's own (`pulls.github_app`): the same GitHub, the same installation tokens."""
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

assert TIMEOUT_SECONDS < ANSWER_SECONDS


class WriterError(Exception):
    """A read of the writer failed: its `code` (`http_<status>`, `timeout`, `unreachable`, `invalid_answer`,
    `rate_limited`), never a body, a header or a token."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class AppWriter:
    """The writer of the executor with the hub's merge App (module docstring)."""

    def __init__(
        self,
        app: AppCredentials,
        *,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._app = app
        self._clock = clock
        self._client = httpx.Client(
            base_url=API_URL,
            timeout=TIMEOUT_SECONDS,
            transport=transport,
            follow_redirects=False,
            headers={
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": API_VERSION,
                "User-Agent": USER_AGENT,
            },
        )
        self._token: tuple[str, float] | None = None

    def __repr__(self) -> str:
        return f"AppWriter(app_id={self._app.app_id})"

    def available(self) -> bool:
        return True

    # --- the token -------------------------------------------------------------------------------------------------

    def _token_value(self) -> str:
        now = self._clock()
        if self._token is not None and now < self._token[1]:
            return self._token[0]
        try:
            answer = self._client.post(
                f"/app/installations/{self._app.installation_id}/access_tokens",
                headers={"Authorization": f"Bearer {app_jwt(self._app, now)}"},
            )
        except httpx.TimeoutException:
            raise WriterError("timeout") from None
        except httpx.TransportError:
            raise WriterError("unreachable") from None
        if answer.status_code != 201:
            raise WriterError(f"http_{answer.status_code}")
        body = _json(answer)
        token = body.get("token")
        if not isinstance(token, str) or not token:
            raise WriterError("invalid_answer")
        renew = now + TOKEN_RENEW_SECONDS
        expires = body.get("expires_at")
        if isinstance(expires, str):
            try:
                at = calendar.timegm(time.strptime(expires, "%Y-%m-%dT%H:%M:%SZ"))
                renew = min(renew, at - TOKEN_MARGIN_SECONDS)
            except ValueError:
                pass
        self._token = (token, renew)
        return token

    def _call(self, method: str, path: str, *, headers: dict[str, str] | None = None, **options: Any) -> httpx.Response:
        """One call with the installation token; a 401 drops the token and asks once more, with the same headers."""
        answer = self._client.request(method, path, headers=self._sent(headers), **options)
        if answer.status_code == 401:
            self._token = None
            answer = self._client.request(method, path, headers=self._sent(headers), **options)
        return answer

    def _sent(self, headers: dict[str, str] | None) -> dict[str, str]:
        return {"Authorization": f"token {self._token_value()}", **(headers or {})}

    def _read(self, method: str, path: str) -> httpx.Response:
        """A read: its answer, `WriterError` for a failed call or one other than `200` (a `404` too)."""
        try:
            answer = self._call(method, path)
        except httpx.TimeoutException:
            raise WriterError("timeout") from None
        except httpx.TransportError:
            raise WriterError("unreachable") from None
        if answer.status_code != 200:
            raise WriterError(f"http_{answer.status_code}")
        return answer

    # --- the reads -------------------------------------------------------------------------------------------------

    def merged_at(self, request: Pinned) -> str | None:
        body = _json(self._read("GET", f"/repos/{request.repo}/pulls/{request.number}"))
        head = body.get("head")
        head_sha = head.get("sha") if isinstance(head, dict) else None
        sha = body.get("merge_commit_sha")
        if body.get("merged") is True and head_sha == request.head_sha and isinstance(sha, str) and SHA.fullmatch(sha):
            return sha
        return None

    def _graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        try:
            answer = self._call("POST", "/graphql", json={"query": query, "variables": variables})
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
        found = self._graphql(_PULL, {"owner": owner, "name": name, "number": request.number})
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
        pull = self._pull(request)
        return pull is not None and pull[1] is not None

    def dequeue(self, request: Pinned) -> bool:
        """Take the pull request out of its base's merge queue; True when it no longer waits there (also when it never
        did), False when that is not known (the executor then keeps the request alive)."""
        try:
            pull = self._pull(request)
            if pull is None or pull[1] is None:
                return True
            done = self._graphql(_DEQUEUE, {"id": pull[0]})
            if not done.get("errors"):
                return True
            again = self._pull(request)
        except WriterError:
            return False
        return again is None or again[1] is None

    # --- the write -------------------------------------------------------------------------------------------------

    def merge(self, request: Pinned, method: str) -> Written:
        self._token_value()  # a failed exchange raises before anything is written (module docstring)
        try:
            answer = self._call(
                "PUT",
                f"/repos/{request.repo}/pulls/{request.number}/merge",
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
            done = self._graphql(_ENQUEUE, {"id": ident, "head": request.head_sha})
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
