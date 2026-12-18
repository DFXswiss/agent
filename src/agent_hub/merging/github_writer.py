"""The hub's own merge writer (ADR-1660 section 7, ADR-1316 D-1): the single write of the merge executor, with the
hub's own GitHub App that merges (`AGENT_HUB_MERGE_APP_*`, `agent_hub.config.HubConfig.merge_app`).

- **Where the key lives.** The App's private key is read at the hub's start and stays in this process; an installation
  token is exchanged for each hour (`POST /app/installations/{id}/access_tokens`, signed with
  `pulls.github_app.app_jwt`, the reader's own signing), kept in memory only and dropped on a 401. No token reaches a
  device, a session, a work VM, a log line or an answer.
- **The merge.** `PUT /repos/{repo}/pulls/{number}/merge` with `sha` the pinned head and the assessment's method:
  GitHub merges only that head (`409` for a moved head), so the hub never merges what it did not assess. `200` with a
  merge commit is `merged`; a refusal (`403`, `404`, `405`, `409`, `422`) is `refused` with `http_<status>`; a timeout,
  a transport error or a `5xx` is `unclear`, which the executor never writes again blindly.
- **A base with a merge queue** (ADR-1471): GitHub refuses the direct merge (`405` naming the merge queue); the writer
  then enqueues the pull request with its pinned head (GraphQL `enqueuePullRequest`, `expectedHeadOid`), which is
  `enqueued` - also when it already waits in the queue -, and GitHub merges it once the queue's required check passed
  on the merge result.
- **The reads.** `merged_at` answers the merge commit when GitHub says the pull request is merged at the pinned head,
  else None; `trusted_config` reads `.github/pr-guard.json` at the tip of the default branch for the assessor
  (`{}` without the file) and loads it with the guard's own schema (`automerge.rules.guard_config`). A failed read
  raises `WriterError`, which leaves the request to its lease (`executor.run_pass`).

Every call is bounded by `TIMEOUT_SECONDS`, well inside `policy.ANSWER_SECONDS`; no redirect is followed.
"""

from __future__ import annotations

import calendar
import re
import time
from collections.abc import Callable
from typing import Any

import httpx

from agent_hub.automerge.rules.guard_config import CONFIG_PATH, load_pr_guard_config
from agent_hub.merging.policy import ANSWER_SECONDS, Pinned, Written
from agent_hub.pulls.github_app import API_URL, API_VERSION, AppCredentials, app_jwt

USER_AGENT = "agent-hub-merge"
TIMEOUT_SECONDS = 20.0
"""The bound of one call to GitHub, below `policy.ANSWER_SECONDS`."""
TOKEN_RENEW_SECONDS = 50 * 60
TOKEN_MARGIN_SECONDS = 5 * 60
SHA = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
REFUSED = frozenset({403, 404, 405, 409, 422})
"""The answers of the merge call that are GitHub's refusal of exactly this merge."""
QUEUE = "merge queue"
"""The words of GitHub's refusal of a direct merge on a base that requires the merge queue (ADR-1471)."""
_PULL_ID = (
    "query($owner: String!, $name: String!, $number: Int!)"
    " { repository(owner: $owner, name: $name) { pullRequest(number: $number) { id } } }"
)
_ENQUEUE = (
    "mutation($id: ID!, $head: GitObjectID!) { enqueuePullRequest(input: {pullRequestId: $id, expectedHeadOid: $head})"
    " { mergeQueueEntry { id } } }"
)

assert TIMEOUT_SECONDS < ANSWER_SECONDS


class WriterError(Exception):
    """A read of the writer failed: its `code` (`http_<status>`, `timeout`, `unreachable`, `invalid_answer`), never a
    body, a header or a token."""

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
        answer = self._client.post(
            f"/app/installations/{self._app.installation_id}/access_tokens",
            headers={"Authorization": f"Bearer {app_jwt(self._app, now)}"},
        )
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

    def _call(self, method: str, path: str, **options: Any) -> httpx.Response:
        """One call with the installation token; a 401 drops the token and asks once more."""
        for attempt in (1, 2):
            headers = {"Authorization": f"token {self._token_value()}", **options.pop("headers", {})}
            answer = self._client.request(method, path, headers=headers, **options)
            if answer.status_code != 401 or attempt == 2:
                return answer
            self._token = None
        raise AssertionError("unreachable")  # pragma: no cover

    # --- the reads -------------------------------------------------------------------------------------------------

    def merged_at(self, request: Pinned) -> str | None:
        answer = self._read("GET", f"/repos/{request.repo}/pulls/{request.number}")
        body = _json(answer)
        head = body.get("head")
        head_sha = head.get("sha") if isinstance(head, dict) else None
        sha = body.get("merge_commit_sha")
        if body.get("merged") is True and head_sha == request.head_sha and isinstance(sha, str) and SHA.fullmatch(sha):
            return sha
        return None

    def trusted_config(self, repo: str, default_branch: str) -> dict[str, Any]:
        """The normalized trusted `.github/pr-guard.json` at the tip of `default_branch`, `{}` without the file."""
        try:
            answer = self._call(
                "GET",
                f"/repos/{repo}/contents/{CONFIG_PATH}",
                params={"ref": default_branch},
                headers={"Accept": "application/vnd.github.raw"},
            )
        except httpx.TimeoutException:
            raise WriterError("timeout") from None
        except httpx.TransportError:
            raise WriterError("unreachable") from None
        if answer.status_code == 404:
            return {}
        if answer.status_code != 200:
            raise WriterError(f"http_{answer.status_code}")
        return load_pr_guard_config(answer.text)

    def _read(self, method: str, path: str) -> httpx.Response:
        try:
            answer = self._call(method, path)
        except httpx.TimeoutException:
            raise WriterError("timeout") from None
        except httpx.TransportError:
            raise WriterError("unreachable") from None
        if answer.status_code != 200:
            raise WriterError(f"http_{answer.status_code}")
        return answer

    # --- the write -------------------------------------------------------------------------------------------------

    def merge(self, request: Pinned, method: str) -> Written:
        try:
            answer = self._call(
                "PUT",
                f"/repos/{request.repo}/pulls/{request.number}/merge",
                json={"sha": request.head_sha, "merge_method": method},
            )
        except (httpx.TimeoutException, httpx.TransportError):
            return Written("unclear", code="timeout")
        # A failed token exchange raises `WriterError` before anything was written: the lease returns the request.
        if answer.status_code == 200:
            sha = _json_or_empty(answer).get("sha")
            if isinstance(sha, str) and SHA.fullmatch(sha):
                return Written("merged", merge_sha=sha)
            return Written("unclear", code="invalid_answer")
        if answer.status_code == 405 and QUEUE in str(_json_or_empty(answer).get("message", "")).lower():
            return self._enqueue(request)
        if answer.status_code in REFUSED:
            return Written("refused", code=f"http_{answer.status_code}")
        return Written("unclear", code=f"http_{answer.status_code}")

    def _graphql(self, query: str, variables: dict[str, Any]) -> dict[str, Any]:
        answer = self._call("POST", "/graphql", json={"query": query, "variables": variables})
        if answer.status_code != 200:
            raise WriterError(f"http_{answer.status_code}")
        return _json(answer)

    def _enqueue(self, request: Pinned) -> Written:
        owner, name = request.repo.split("/", 1)
        try:
            found = self._graphql(_PULL_ID, {"owner": owner, "name": name, "number": request.number})
            pull = ((found.get("data") or {}).get("repository") or {}).get("pullRequest") or {}
            ident = pull.get("id")
            if not isinstance(ident, str) or not ident:
                return Written("refused", code="queue_pull_unknown")
            done = self._graphql(_ENQUEUE, {"id": ident, "head": request.head_sha})
        except (httpx.TimeoutException, httpx.TransportError):
            return Written("unclear", code="timeout")
        except WriterError as error:
            return Written("unclear", code=error.code)
        errors = done.get("errors")
        if not errors:
            return Written("enqueued")
        text = " ".join(str(item.get("message", "")) for item in errors if isinstance(item, dict)).lower()
        if "already" in text and "queue" in text:
            return Written("enqueued")
        return Written("refused", code="queue_refused")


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
