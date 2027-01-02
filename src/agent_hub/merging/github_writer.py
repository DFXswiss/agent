"""The hub's merge writer (ADR-1660 section 7): the single write of the merge executor, with the one GitHub App of DFX
Agent (the owner's decision of 2026-12-19, superseding a separate merge App of ADR-1316 D-1).

- **Tokens.** The writer holds no key and exchanges no token itself: every call asks the hub's shared credential
  provider (`merging.policy.TokenSource`) for a token limited to exactly the request's repository and
  exactly the operation's permissions, for the organization that asked (the request's `org`; a provider that holds
  another organization's installation refuses) - `READ` (`pull_requests` and `metadata` read) for the reads, `WRITE`
  (`contents` and `pull_requests` write, `metadata` read, the operation `merge`) for the merge and its enqueue of a
  head whose kept facts rule out a change below `.github/workflows/` and for every dequeue, which changes no file, and
  `WORKFLOWS` (the same and `workflows` write, the operation `merge.workflows`) for the merge and its enqueue of a head
  that changes a workflow file or may (`_chosen`, `Pinned.workflows` in three states; ADR-1759 section 3), whatever
  the merge method - never an installation-wide token, also not as a fallback. GitHub refuses a GitHub App's merge that
  changes a workflow file without `workflows`, so the wider token is asked for exactly then and the smaller one for
  every other merge. A provider that cannot give exactly that raises `TokenUnavailable`, which is `WriterError` with
  its code: nothing is written. Only a lasting refusal of `merge.workflows` (`WORKFLOWS_TOKEN_REFUSALS`) while `merge`
  is given differs: a head that changes a workflow file ends `refused` with `policy.WORKFLOWS_REFUSED`, since no later
  attempt gets that token either, and a head not known is written with `merge`, so GitHub's own refusal decides. A
  passing refusal (a `5xx`, a rate limit, a malformed answer) is never lasting. A `401` drops that token at the provider
  and asks once more. No token reaches a device, a session, a work VM, a log line or an answer.
- **One write more with `workflows`** (`_again`): a merge commit or a rebase carries every commit of the head while the
  file list shows only their sum, so a workflow file changed and taken back may still be refused. Only when GitHub
  refuses a write with `WRITE` and names the missing permission `workflows` (`workflows_refusal`: the merge call's
  refusal and the enqueue's error alike) does the writer write exactly once more, with `WORKFLOWS`, at the same pinned
  head. The token of that write is asked where it is sent, also again after a `401`; a lasting refusal of it there, or
  GitHub's second refusal naming `workflows`, is `policy.WORKFLOWS_REFUSED`; a passing refusal of the token is
  `unclear`, nothing written. Only GitHub's own text (`message` as a string) counts, and only when it is GitHub's
  wording as a whole, and only when the answer as a whole is that refusal: a message that quotes or embeds those
  words, a merge call's answer that also carries a sign of a merge (`merged`, a commit SHA: `unclear`, which the
  executor reads once), and an enqueue answer that mixes the refusal with another error, an error of another field or
  of another type, a malformed item or enqueue data, is no such refusal (`enqueue_refused_for_workflows`; one read).
  An unclear first answer (a timeout, a `5xx`, the rate limit) and a refusal for another reason never lead to it.
- **The token of `WORKFLOWS` is never kept** (`dfx_app.provider.UNKEPT`): the source mints it for each write that
  needs it - taken right before the merge call (`_chosen`) and used for that call alone, asked where the enqueue or the
  one write more is sent - so GitHub judges the installation's present grant at that moment; a `401` mints it once
  more. One exchange per such write, none for any other.
- **The merge.** `PUT /repos/{repo}/pulls/{number}/merge` with `sha` the pinned head and the assessment's method:
  GitHub merges only that head (`409` for a moved head), so the hub never merges what it did not assess. Every answer
  has one class before anything else is done with it (`merge_class`): `200` with `merged` true and a merge commit is
  `merged`; a refusal (`403`, `404`, `405`, `409`, `422`) without a sign of a merge is `refused` with `http_<status>`,
  the whole refusal for the missing permission `workflows` (`workflows_refusal`) leads to the one write more of
  `_again` after a write with `WRITE` and is `refused` with `policy.WORKFLOWS_REFUSED` after one with `WORKFLOWS`;
  everything else - a timeout, a transport error, a `5xx`, a `403` of GitHub's rate limit (`RATE_LIMITED`), a `200`
  that is not all of a merge, a refusal beside a sign of a merge - is `unclear`, which writes nothing more and which the
  executor never writes again before it read the pull request's merge state. The token is taken before the write: a
  token the provider does not give raises `WriterError`, nothing was written, and the executor puts the request back
  without an attempt.
- **The check right before every send** (follow-up of #4526, point S4): every write carries the executor's check of what
  it rests on (`Pinned.check`): the conditions on rules documents, no link set `off` for a merge the hub asked for by
  itself (`opt_out`), a merge owner's exemption, the word that lets Review 2 follow the merge (ADR-1153) and the kept
  facts of the head; the writer calls it after the token it fetched and right before each send of the merge write - the
  merge call, its send again after a `401`, the one write more with `workflows` and the enqueue mutation -, never before
  a read or a dequeue. It reads the hub's own facts in a
  transaction of its own that ends before the send (no lock and no transaction is held across the network call, and
  GitHub is not read, E-93); `policy.ProofLost` sends nothing.
- **A base with a merge queue** (ADR-1471): GitHub refuses the direct merge (`405` naming the merge queue); the writer
  then enqueues the pull request with its pinned head (GraphQL `enqueuePullRequest`, `expectedHeadOid`), which is
  `enqueued` only without any error and with GitHub's queue entry (`enqueue_class`); an answer that is as a whole the
  refusal for the missing permission `workflows` is GitHub's definite refusal, classed with no read: the one write more
  of `_again` after an enqueue with `WRITE`, `policy.WORKFLOWS_REFUSED` after one with `WORKFLOWS`. Every other answer
  is `enqueued` when GitHub's one read then shows the pull request in the queue (`queued`), and `refused`
  (`queue_refused`) when it shows it is not there - which the executor records only after it read that the pull
  request is not merged, since GitHub may merge an entry before that read -, so a merge reads the pull request at most
  twice here. A token the source refuses for the mutation means it was not sent (`TokenRefused`). Once the mutation
  was sent, an answer that did not come (a timeout, a `5xx`, the rate limit, a read that failed) is `enqueued` with the
  code `unclear`: GitHub may hold it, so the executor looks at it as at every enqueued request. `queued` reads whether
  the pull request waits in its base's queue, `dequeue` takes it out (`dequeuePullRequest`) - the executor does that
  before it ends an enqueued request in any way but `merged` (`executor`), so a cancel, a revoke or a freeze holds.
- **The read.** `merged_at` answers the merge commit when GitHub says the pull request is merged at the pinned head,
  else None; merged at the pinned head without a valid merge commit is `WriterError` `invalid_answer`, never "not
  merged". A failed read raises `WriterError`, which leaves the request to its lease (`executor.run_pass`). The executor
  reads it only before a further write of a request and in its looks at the merge queue, never after a refusal
  (`executor._record`, KONZEPT E-93).
- **Why GitHub refused** (ADR-1660 section 4, addendum of 2026-12-29): every answer that is GitHub's refusal of the
  merge call or of the enqueue - also a moved base, which stays `unclear`, and a `4xx` of the sent enqueue mutation
  that is no rate limit, which stays `enqueued` with `unclear` (`WriterError.status`) - carries GitHub's HTTP status
  and one class of `CAUSES` by GitHub's own words (`refusal_cause`, `enqueue_cause`) in `Written.status` and
  `Written.cause`, which the executor keeps in the request's audit row. GitHub's text is never kept, and no decision
  reads either.

- **The organization's scope** (ADR-1778): the writer acts only for the organization whose installation the provider
  holds and only on the repositories that organization authorized (`access`, `agent_hub.github_access`); a request
  of another organization or outside the scope is refused `not_found` before any token is asked.

- **The hub's meter** (`agent_hub.github_budgets.hub_meter`, ADR-1914 section 2a): every request names the
  installation its token was minted for (`metered_token` of the token source, ADR-2842; `meter_identity` of a source
  with one installation), so ADR-2032 S0's counter counts it under that credential and the exit
  `merge_writer`, the lane `write` (`hub_meter.LANE_OF_EXIT`); the meter takes every answer's rate headers, GitHub's
  word, and an answer of GitHub's rate limit (a `403` or `429` naming it, a GraphQL `RATE_LIMITED`) as a held write, so
  the writer's credential appears in the capacity view and each such wait is a recorded defect.

Every call is bounded by `TIMEOUT_SECONDS`, well inside `policy.ANSWER_SECONDS`; no redirect is followed.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any, NamedTuple

import httpx

from agent_hub.github_budgets import hub_meter
from agent_hub.merging.policy import (
    ANSWER_SECONDS,
    GONE,
    REMOVED,
    WORKFLOWS_REFUSED,
    Pinned,
    TokenSource,
    TokenUnavailable,
    Written,
)
from agent_hub.pulls.github_app import API_URL, API_VERSION, TIMEOUT_SECONDS

USER_AGENT = "agent-hub-merge"
READ: Mapping[str, str] = MappingProxyType({"metadata": "read", "pull_requests": "read"})
"""The permissions of the writer's reads (`merged_at`, the merge queue's state)."""
WRITE: Mapping[str, str] = MappingProxyType({"contents": "write", "metadata": "read", "pull_requests": "write"})
"""The permissions of the merge and its enqueue (`enqueuePullRequest`) of a head whose kept facts rule out a change of a
workflow file, and of every dequeue (`dequeuePullRequest`): the operation `merge` of `dfx_app.json`."""
WORKFLOWS: Mapping[str, str] = MappingProxyType({**WRITE, "workflows": "write"})
"""The same for the merge and its enqueue of every other head (`_chosen`): the operation `merge.workflows` of
`dfx_app.json` (ADR-1759 section 3), without which GitHub refuses a GitHub App's merge that changes a file below
`.github/workflows/`."""
WORKFLOWS_TOKEN_REFUSALS = frozenset({"token_permission_missing", "token_not_granted"})
"""The writer's codes of a token the source refuses for good for its scope: the shared provider's `permission_missing`
(the installation lacks a permission of the operation) and `not_granted` (GitHub's `422` to the exchange), which the
organization's own installation answers too (`github_access.InstallationTokens`). Never `scope_refused`, which the
latter also answers to a `5xx`, a rate limit or a malformed answer, and never `token_forbidden` (GitHub's `403` to the
exchange, a suspended installation): nothing is written, and the executor puts the request back - `unwritten` before
any write, `unclear` for the one write more (`_again`) - so only the `422` ends it (ADR-1759 section 3). For `WORKFLOWS`
such a refusal decides only when a token of `WRITE` is given (`AppWriter._granted`): then the permission `workflows` is
the one missing (`_chosen`)."""
_WORKFLOWS_WORDS = re.compile(
    r"refusing to allow a GitHub App to create or update workflow `\.github/workflows/[^`\n]+` without `workflows`"
    r" permission"
)
"""GitHub's words of a refusal for the missing permission `workflows`, in REST and GraphQL alike: "refusing to allow a
GitHub App to create or update workflow `.github/workflows/<name>` without `workflows` permission". Compared with the
whole message (`fullmatch`, case and backticks as GitHub writes them): a message that only quotes or embeds these words,
carries more text before or after them, or words them otherwise is no such refusal (Review 2 of #4101)."""
_WORKFLOWS_GRAPHQL = re.compile(r"(?:Pull request )?" + _WORKFLOWS_WORDS.pattern)
"""The same words as an error of the enqueue mutation (`_enqueue_refusal`): GitHub's GraphQL API may put `Pull request `
before them (Review 1 of #4187 at 3a67f86b). Still compared with the whole message: the prefix exactly once, as GitHub
writes it, and nothing else before or after; never for the merge call's REST answer."""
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
ENQUEUE_PATHS: tuple[list[str] | None, ...] = (None, ["enqueuePullRequest"])
"""The paths an error of the enqueue mutation may name to be its refusal (`_enqueue_refusal`): none, or its field."""
REFUSAL_TYPES: tuple[str | None, ...] = (None, "FORBIDDEN", "UNPROCESSABLE")
"""The GraphQL error types of a refusal (`_enqueue_refusal`): none named, or GitHub's types of a refused write; any
other type (`NOT_FOUND`, `RATE_LIMITED`, one GitHub adds later) contradicts it."""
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
"""The code of a request on whose repository the scope does not decide yet (`AppWriter.access`): put back, never
ended."""
MERGED = "merged"
"""The class of a merge answer that is GitHub's merge (`merge_class`): `200`, `merged` true and a commit SHA."""
LACKING = "lacking"
"""The class of an answer that is as a whole GitHub's refusal for the missing permission `workflows` (`merge_class`,
`enqueue_class`)."""
QUEUED = "queue"
"""The class of a merge answer that is GitHub's refusal of a direct merge on a base with a merge queue
(`merge_class`)."""
REFUSAL = "refused"
"""The class of a merge answer that is GitHub's refusal of exactly this merge for another reason (`merge_class`)."""
UNCLEAR = "unclear"
"""The class of every other answer (`merge_class`, `enqueue_class`): nothing written more, nothing recorded, the pull
request's state read (Review 2 of #4187 at 0e71c55e)."""
ENQUEUED_CLASS = "enqueued"
"""The class of an enqueue answer that is GitHub's queue entry without any error (`enqueue_class`)."""
CAUSES = (
    "workflows",
    "queue",
    "draft",
    "head_moved",
    "base_moved",
    "review_required",
    "required_check",
    "merge_method",
    "not_mergeable",
    "forbidden",
    "not_found",
    "silent",
    "other",
)
"""The closed list of the classes of GitHub's refusal of a merge or an enqueue (`refusal_cause`), which the executor
keeps with GitHub's HTTP status in the request's audit row (`github_cause`, `contracts/audit/pr.merge_request.json`):
visible only, no decision reads it. GitHub's text itself is never kept (it may name a file or a branch)."""
_CAUSE_WORDS: tuple[tuple[str, str], ...] = (
    ("`workflows` permission", "workflows"),
    (QUEUE, "queue"),
    ("draft", "draft"),
    ("head branch was modified", "head_moved"),
    (BASE_MOVED, "base_moved"),
    ("review", "review_required"),
    ("status check", "required_check"),
    ("not allowed", "merge_method"),
    ("not mergeable", "not_mergeable"),
)
"""GitHub's words of each class (`refusal_cause`), compared in this order with its message in lower case: the words of
a moved head or base come before `review`, as GitHub's text of both asks to review and try again."""
_CAUSE_KINDS: dict[int | str, str] = {
    403: "forbidden",
    404: "not_found",
    "FORBIDDEN": "forbidden",
    "NOT_FOUND": "not_found",
}
"""The class of a message none of `_CAUSE_WORDS` names, by GitHub's GraphQL error type or its HTTP status."""

assert TIMEOUT_SECONDS < ANSWER_SECONDS


class WriterError(Exception):
    """A read of the writer failed: its `code` (`http_<status>`, `timeout`, `unreachable`, `invalid_answer`,
    `rate_limited`), never a body, a header or a token; where GitHub refused the call (`_graphql`: a `4xx` that is no
    rate limit and no `401`) also its HTTP `status` and the class of its words (`cause`, `refusal_cause`)."""

    def __init__(self, code: str, *, status: int | None = None, cause: str | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.status = status
        self.cause = cause


class TokenRefused(WriterError):
    """The token source gave no token for a call (`token_<code>`): the call was not sent, so nothing of it reached
    GitHub. Kept apart from a failed or lost answer, so the one write more (`AppWriter._again`) and the enqueue
    (`AppWriter._send`) never take a refused token for an answer GitHub may hold."""


class AppWriter:
    """The writer of the executor with the one App of DFX Agent through the shared provider (module docstring)."""

    def __init__(
        self,
        tokens: TokenSource,
        *,
        access: Callable[[str, str], bool | None],
        transport: httpx.BaseTransport | None = None,
        api_url: str = API_URL,
    ) -> None:
        self._tokens = tokens
        self._access = access
        """Whether organization `org` may have repository `repo` written through the installation the provider holds
        (`agent_hub.github_access.Scope.permission`, ADR-1778): a request outside it is refused `not_found` before a
        token is asked - its merge `refused`, its reads `WriterError` - so another organization's repository and one
        outside the scope look alike. None while the scope does not decide on the repository yet (`Scope.decides`,
        GitHub has not answered what the installation of its account reaches), which is no refusal: the merge and the
        reads raise `WriterError` `scope_unknown`, so the executor puts the request back and asks again, and ends
        nothing for good. One question with one answer: another thread refreshes the scope meanwhile."""
        from agent_hub import github_calls  # noqa: PLC0415 - here, so the module's imports stay as they are

        self._client = github_calls.counted(  # every request counted (ADR-2032 S0); the client is as before
            httpx.Client(
                base_url=api_url,
                timeout=TIMEOUT_SECONDS,
                transport=transport,
                follow_redirects=False,
                headers={
                    "Accept": "application/vnd.github+json",
                    "X-GitHub-Api-Version": API_VERSION,
                    "User-Agent": USER_AGENT,
                },
            ),
            github_calls.MERGE_WRITER,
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

    def _token(self, request: Pinned, scope: Mapping[str, str]) -> tuple[str, str | None]:
        """A token of exactly the request's repository and `scope` from the shared provider, for the organization that
        asked (`request.org`, module docstring), and the installation it was minted for as the hub's meter names it
        (None for a source without one): the credential of this very token, whatever installation serves the repository
        when GitHub answers."""
        named = getattr(self._tokens, "metered_token", None)
        try:
            if callable(named):
                token, identity = named(request.repo, scope, org=request.org)
                return str(token), identity
            token = self._tokens.token(request.repo, scope, org=request.org)
        except TokenUnavailable as refused:
            raise TokenRefused(f"token_{refused.code}") from None
        return token, getattr(self._tokens, "meter_identity", None)

    def _granted(self, request: Pinned, scope: Mapping[str, str]) -> bool:
        """Whether the token source gives a token of `scope` for the request: after a lasting refusal of `WORKFLOWS`,
        a given `WRITE` names the permission `workflows` as the one the installation lacks (`_chosen`)."""
        try:
            self._token(request, scope)
        except WriterError:
            return False
        return True

    def _call(
        self,
        method: str,
        path: str,
        request: Pinned,
        scope: Mapping[str, str],
        minted: tuple[str, str | None] | None = None,
        *,
        write: bool = False,
        **options: Any,
    ) -> httpx.Response:
        """One call with a token of the request's repository and `scope` - `minted` when the caller took it for exactly
        this call (`_chosen`), else asked here; a 401 drops that token at the provider and asks once more. A `write` of
        the merge (the merge call, the enqueue) calls the request's check of what it rests on (`Pinned.check`) after the
        token and right before each send, the second after a `401` too: `policy.ProofLost` sends nothing."""
        token, identity = minted or self._token(request, scope)
        if write and request.check is not None:
            request.check()
        answer = self._sent(method, path, token, identity, options)
        if answer.status_code == 401:
            self._tokens.drop(request.repo, scope, token, org=request.org)
            token, identity = self._token(request, scope)  # perhaps of another installation: its own identity
            if write and request.check is not None:
                request.check()
            answer = self._sent(method, path, token, identity, options)
        return answer

    def _sent(
        self, method: str, path: str, token: str, identity: str | None, options: Mapping[str, Any]
    ) -> httpx.Response:
        """One request with `token`, counted (S0) and measured under the credential that token is (`identity`)."""
        from agent_hub import github_calls  # noqa: PLC0415 - as in `__init__`, so the module's imports stay as they are

        noted = getattr(self._tokens, "sent", None)  # the shared provider counts what comes from the writer's reserve
        if callable(noted):
            noted(identity)
        answer = self._client.request(
            method,
            path,
            headers={"Authorization": f"token {token}"},
            extensions=github_calls.identified(identity),
            **options,
        )
        self._measure(path, answer, identity)
        return answer

    def _measure(self, path: str, answer: httpx.Response, identity: str | None) -> None:
        """The answer in the hub's meter (`hub_meter`, lane `write`, ADR-1914 section 2a): GitHub's rate headers, and a
        held request when GitHub refused it for its rate limit; the request itself ADR-2032 S0 counts (`_call`)."""
        resource = hub_meter.GRAPHQL if path == "/graphql" else hub_meter.CORE
        hub_meter.measure(
            identity, answer.status_code, answer.headers, lane=hub_meter.WRITE, resource=resource, now=time.time()
        )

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

    def _scoped(self, request: Pinned) -> None:
        """`WriterError` for a request outside the organization's scope (`access`): `not_found` once the scope decides
        on its repository, `scope_unknown` before."""
        permitted = self._access(request.org, request.repo)
        if not permitted:
            raise WriterError(SCOPE_UNKNOWN if permitted is None else SCOPE_REFUSED)

    def merged_at(self, request: Pinned) -> str | None:
        """The merge commit when GitHub says the pull request is merged at the pinned head (module docstring, "The
        read"), None when it says it is not merged there. An answer that says merged at the pinned head without a valid
        merge commit tells nothing (Review 2 of #4187 at 515e2272): `WriterError` `invalid_answer`, so no caller takes
        it for "not merged" and records a refusal of a merged pull request."""
        self._scoped(request)
        body = _json(self._read("GET", f"/repos/{request.repo}/pulls/{request.number}", request))
        head = body.get("head")
        head_sha = head.get("sha") if isinstance(head, dict) else None
        if body.get("merged") is not True or head_sha != request.head_sha:
            return None
        sha = body.get("merge_commit_sha")
        if not (isinstance(sha, str) and SHA.fullmatch(sha)):
            raise WriterError("invalid_answer")
        return sha

    def _graphql(
        self, query: str, variables: dict[str, Any], request: Pinned, scope: Mapping[str, str], *, write: bool = False
    ) -> dict[str, Any]:
        try:
            body = {"query": query, "variables": variables}
            answer = self._call("POST", "/graphql", request, scope, write=write, json=body)
        except httpx.TimeoutException:
            raise WriterError("timeout") from None
        except httpx.TransportError:
            raise WriterError("unreachable") from None
        if answer.status_code != 200:
            code, status = f"http_{answer.status_code}", answer.status_code
            if 400 <= status < 500 and status != 401 and not _rate_limited(answer):  # GitHub's refusal of the call
                cause = refusal_cause(status, _json_or_empty(answer).get("message"))
                raise WriterError(code, status=status, cause=cause)
            raise WriterError(code)
        found = _json(answer)
        errors = found.get("errors")
        if isinstance(errors, list) and any(
            isinstance(item, dict) and item.get("type") == RATE_LIMITED for item in errors
        ):
            from agent_hub import github_calls  # noqa: PLC0415 - as in `__init__`

            wait = hub_meter.wait_of(answer.headers, time.time())
            identity = answer.request.extensions.get(github_calls.IDENTITY)  # the credential it spent (`_call`)
            hub_meter.METER.held(identity, hub_meter.GRAPHQL, lane=hub_meter.WRITE, seconds=wait)
            raise WriterError("rate_limited")
        return found

    def _pull(self, request: Pinned) -> tuple[str, str | None] | None:
        """The pull request's node ID and its merge queue entry (None outside the queue); None only for one GitHub
        answers as unknown (`pullRequest` null, with no error or only `NOT_FOUND`, or `repository` null with
        `NOT_FOUND`). Any other error or a malformed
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
        repository = data.get("repository", "") if isinstance(data, dict) else ""
        if repository is None and errors:
            return None  # the repository itself is not found
        # left out is no null: the answer tells nothing (Review 2 of #5251; of the repository, Review 2 of #5291)
        if not isinstance(repository, dict) or "pullRequest" not in repository:
            raise WriterError("invalid_answer")
        pull = repository["pullRequest"]
        if pull is None:
            return None
        ident = pull.get("id") if isinstance(pull, dict) else None
        if not isinstance(ident, str) or not ident or "mergeQueueEntry" not in pull:
            raise WriterError("invalid_answer")
        entry = pull["mergeQueueEntry"]
        if entry is None:
            return ident, None
        queued = entry.get("id") if isinstance(entry, dict) else None
        if not isinstance(queued, str) or not queued:  # an entry without its ID is no "not in the queue"
            raise WriterError("invalid_answer")
        return ident, queued

    def queued(self, request: Pinned) -> bool:
        """Whether the pull request waits in its base's merge queue; `WriterError` when GitHub does not tell."""
        self._scoped(request)
        pull = self._pull(request)
        return pull is not None and pull[1] is not None

    def dequeue(self, request: Pinned) -> str | None:
        """Take the pull request out of its base's merge queue: `REMOVED` when this call took it out, `GONE` when it no
        longer waits there without that (its queue may have merged it, or dropped it before), None when it is not known
        to be out - also when GitHub erred on the removal or answered it without naming that entry (`_removed`), and
        while the scope is not known. The executor then keeps the request enqueued; nothing is read again for that
        answer (KONZEPT E-93). A request outside a known scope raises `WriterError` `not_found`: the hub cannot take it
        out, and the executor settles it (`executor._out_of_queue`)."""
        try:
            self._scoped(request)
        except WriterError as refused:
            if refused.code == SCOPE_REFUSED:
                raise
            return None
        try:
            pull = self._pull(request)
            if pull is None or pull[1] is None:
                return GONE
            done = self._graphql(_DEQUEUE, {"id": pull[0]}, request, WRITE)  # it changes no file: no `workflows`
        except WriterError:
            return None
        return REMOVED if _removed(done, pull[1]) else None

    # --- the write -------------------------------------------------------------------------------------------------

    def merge(self, request: Pinned, method: str) -> Written:
        permitted = self._access(request.org, request.repo)
        if permitted is None:  # not decided yet: no refusal, the executor puts it back unwritten
            raise WriterError(SCOPE_UNKNOWN)
        if not permitted:  # outside the organization's scope: nothing asked (ADR-1778)
            return Written("refused", code=SCOPE_REFUSED)
        return self._merge(request, method)

    def _merge(self, request: Pinned, method: str) -> Written:
        chosen = self._chosen(request)  # a token not given raises before anything is written
        if isinstance(chosen, Written):
            return chosen
        scope, minted = chosen
        try:
            return self._put(request, method, scope, minted)
        except TokenRefused as refused:
            # `WORKFLOWS` refused for good where the write is sent (after a `401`): nothing was sent, and the rule of
            # `_chosen` decides as it would have before the write; any other refusal stays unwritten
            if scope is WORKFLOWS and refused.code in WORKFLOWS_TOKEN_REFUSALS:
                decided = self._lacking(request, refused)
                if isinstance(decided, Written):
                    return decided
            raise

    def _put(
        self, request: Pinned, method: str, scope: Mapping[str, str], minted: tuple[str, str | None] | None = None
    ) -> Written:
        """The merge call of the pinned head with a token of `scope` (module docstring, "The merge"), `minted` for it
        when `_chosen` took it."""
        try:
            answer = self._call(
                "PUT",
                f"/repos/{request.repo}/pulls/{request.number}/merge",
                request,
                scope,
                minted,
                write=True,
                json={"sha": request.head_sha, "merge_method": method},
            )
        except (httpx.TimeoutException, httpx.TransportError):
            return Written("unclear", code="timeout")
        return self._answered(request, method, answer, scope)

    def _again(self, request: Pinned, write: Callable[[Mapping[str, str]], Written], status: int | None) -> Written:
        """The one write more with `WORKFLOWS` after GitHub refused the write with `WRITE` for the missing permission
        `workflows` (module docstring): `write` once with that token at the same pinned head, which never leads to a
        further one. The token is asked exactly where the write is sent (`_call`, also its second ask after a `401`),
        never in a check before it: when the source refuses it there (`TokenRefused`, the write was not sent) it is
        `policy.WORKFLOWS_REFUSED` for a refusal for good (`WORKFLOWS_TOKEN_REFUSALS`; the first write's token of
        `WRITE` was given) and `unclear` with its code for a passing one - nothing written either way; both keep the
        first write's refusal (`status`, the class `workflows`), the last word GitHub said."""
        try:
            return write(WORKFLOWS)
        except TokenRefused as refused:
            if refused.code in WORKFLOWS_TOKEN_REFUSALS:
                return Written("refused", code=WORKFLOWS_REFUSED, status=status, cause="workflows")
            return Written("unclear", code=refused.code, status=status, cause="workflows")

    def _chosen(self, request: Pinned) -> tuple[Mapping[str, str], tuple[str, str | None] | None] | Written:
        """The permissions the merge call is written with, by the three states of `Pinned.workflows` (module
        docstring, "Tokens"): `WRITE` for a head that changes no workflow file, its kept token asked once more where the
        call is sent; `WORKFLOWS` for one that does or may, with the token taken here for exactly that call. A token of
        `WORKFLOWS` is never kept (`dfx_app.provider.UNKEPT`): the one taken here is minted right before the merge call
        and used for it alone, so asking for it costs no exchange of its own (`_call`). When the source refuses
        `WORKFLOWS` for good, `_lacking` decides."""
        if request.workflows is False:
            self._token(request, WRITE)
            return WRITE, None
        try:
            return WORKFLOWS, self._token(request, WORKFLOWS)
        except WriterError as refused:
            decided = self._lacking(request, refused)
            return decided if isinstance(decided, Written) else (decided, None)

    def _lacking(self, request: Pinned, refused: WriterError) -> Mapping[str, str] | Written:
        """The source refused `WORKFLOWS`: for good (`WORKFLOWS_TOKEN_REFUSALS`) while it gives `WRITE`, a head that
        changes a workflow file ends `refused` with `policy.WORKFLOWS_REFUSED` (no attempt gets that token), and one
        not known is written with `WRITE`, so GitHub's own refusal decides (`workflows_refusal`): no right GitHub would
        not give. Every other refusal raises its `WriterError`."""
        if refused.code not in WORKFLOWS_TOKEN_REFUSALS or not self._granted(request, WRITE):
            raise refused
        if request.workflows is None:
            return WRITE  # not known whether it changes a workflow file: GitHub's answer decides
        return Written("refused", code=WORKFLOWS_REFUSED)

    def _answered(self, request: Pinned, method: str, answer: httpx.Response, scope: Mapping[str, str]) -> Written:
        """GitHub's answer to the merge call as the writer's answer, by its one class (`merge_class`, before anything
        else): `merged`; the refusal for `workflows` - after a call with `WRITE` the one write more with `WORKFLOWS`
        (`_again`), after one with `WORKFLOWS` `policy.WORKFLOWS_REFUSED`; the merge queue's refusal - the enqueue
        (`_enqueue`); another refusal - `refused`; and `unclear`, which writes nothing more and records nothing: the
        executor reads the pull request's merge state before any later write (`executor._retried`)."""
        body = _json_or_empty(answer)
        classed = merge_class(answer.status_code, body, rate_limited=_rate_limited(answer))
        if classed.kind == MERGED:
            return Written("merged", merge_sha=classed.code)
        # GitHub's refusal keeps its status and class (`refusal_cause`), also a moved base, which stays unclear
        refused = classed.kind in (LACKING, REFUSAL) or classed.code == "base_moved"
        status = answer.status_code if refused else None
        cause = refusal_cause(answer.status_code, body.get("message")) if refused else None
        if classed.kind == LACKING:
            if scope is WRITE:
                return self._again(request, lambda wider: self._put(request, method, wider), status)
            return Written("refused", code=WORKFLOWS_REFUSED, status=status, cause=cause)
        if classed.kind == QUEUED:
            return self._enqueue(request, scope)
        outcome = "refused" if classed.kind == REFUSAL else "unclear"
        return Written(outcome, code=classed.code, status=status, cause=cause)

    def _enqueue(self, request: Pinned, scope: Mapping[str, str]) -> Written:
        try:
            pull = self._pull(request)
        except WriterError as error:
            return Written("unclear", code=error.code)  # nothing was sent yet
        if pull is None:  # GitHub's read answered the pull request unknown (`_pull`)
            return Written("refused", code="queue_pull_unknown", status=200, cause="not_found")
        return Written("enqueued") if pull[1] is not None else self._send(request, pull[0], scope)

    def _send(self, request: Pinned, ident: str, scope: Mapping[str, str]) -> Written:
        """The enqueue mutation of a pull request that is not in the queue yet (`_enqueue`), with the permissions of
        the merge call it follows (`_chosen`). A token the source refuses raises `TokenRefused`: the mutation was not
        sent. The answer has one class (`enqueue_class`, before anything else): `enqueued` only without any error and
        with GitHub's queue entry; GitHub's refusal for the missing permission `workflows` as the whole answer
        (`enqueue_refused_for_workflows`), with no read: the one write more (`_again`) after an enqueue with `WRITE`,
        `policy.WORKFLOWS_REFUSED` after one with `WORKFLOWS`; every other answer - errors beside enqueue data, no
        entry, malformed - is unclear and never written a second time: one read of the pull request settles it
        (`_settled`, at most two reads per merge: `_enqueue`'s and this one), and the executor reads the merge state
        before it records a refusal (`executor._record`), since GitHub may have merged an entry meanwhile."""
        try:
            done = self._graphql(_ENQUEUE, {"id": ident, "head": request.head_sha}, request, scope, write=True)
        except TokenRefused:
            raise  # not sent: no answer GitHub may hold
        except WriterError as error:  # sent: GitHub may hold it (module docstring); a refusal keeps what it said
            return Written("enqueued", code="unclear", status=error.status, cause=error.cause)
        classed = enqueue_class(done)
        if classed == ENQUEUED_CLASS:
            return Written("enqueued")
        if classed == LACKING:  # only GitHub's unambiguous refusal: never one with enqueue data
            if scope is WRITE:
                return self._again(request, lambda wider: self._send(request, ident, wider), 200)
            return Written("refused", code=WORKFLOWS_REFUSED, status=200, cause="workflows")
        return self._settled(request, done)

    def _settled(self, request: Pinned, done: Mapping[str, Any]) -> Written:
        """The one read after an unclear enqueue answer `done` (`_send`): `enqueued` when GitHub shows the pull request
        in the queue, `refused` (`queue_refused`, with the class of `done`'s first error, `enqueue_cause`) when it shows
        it is not there - which the executor records only after it read that the pull request is not merged
        (`executor._record`) -, `enqueued` with `unclear` when the read fails, which the executor's look at enqueued
        requests settles."""
        try:
            again = self._pull(request)
        except WriterError:
            return Written("enqueued", code="unclear")
        if again is not None and again[1] is not None:
            return Written("enqueued")
        return Written("refused", code="queue_refused", status=200, cause=enqueue_cause(done))


def refusal_cause(status: int, message: object, *, kind: object = None) -> str:
    """The class of GitHub's refusal (`CAUSES`) by its own words: the first of `_CAUSE_WORDS` its message names, else
    `forbidden` or `not_found` by the GraphQL error type `kind` or the HTTP `status`, else `other`; `silent` when GitHub
    gave no message. Only for what is shown: the writer's decisions stay with `merge_class` and `enqueue_class`."""
    if not isinstance(message, str) or not message.strip():
        return "silent"
    lowered = message.lower()
    found = next((cause for words, cause in _CAUSE_WORDS if words in lowered), None)
    return found or _CAUSE_KINDS.get(kind if isinstance(kind, str) else status, "other")


def enqueue_cause(done: Mapping[str, Any]) -> str:
    """`refusal_cause` of an answer to the enqueue mutation, by its first error (`silent` without one)."""
    errors = done.get("errors")
    first = errors[0] if isinstance(errors, list) and errors and isinstance(errors[0], dict) else {}
    return refusal_cause(200, first.get("message"), kind=first.get("type"))


def workflows_refusal(message: object, *, graphql: bool = False) -> bool:
    """Whether GitHub's `message` as a whole is its refusal of a write for the missing permission `workflows`
    (`_WORKFLOWS_WORDS`; with `graphql`, an error of the enqueue mutation, also in GitHub's GraphQL form with the prefix
    `Pull request `, `_WORKFLOWS_GRAPHQL`)."""
    words = _WORKFLOWS_GRAPHQL if graphql else _WORKFLOWS_WORDS
    return isinstance(message, str) and words.fullmatch(message) is not None


class Classed(NamedTuple):
    """The one class of a merge answer (`merge_class`) and its code: the merge commit for `MERGED`, `http_<status>`
    for `REFUSAL`, the reason for `UNCLEAR`, None otherwise."""

    kind: str
    code: str | None = None


def merge_class(status: int, body: Mapping[str, Any], *, rate_limited: bool = False) -> Classed:
    """The one class of GitHub's answer to the merge call, decided before anything else is done with it (Review 2 of
    #4187 at 0e71c55e):

    - `MERGED` only for `200` with `merged` exactly true and a valid commit SHA (`sha`), and no refusal's words in its
      message;
    - `LACKING` only when the whole answer is GitHub's refusal for the missing permission `workflows`: a refusing
      status (`REFUSED`), the message wholly GitHub's words (`workflows_refusal`) and no sign of a merge
      (`_merge_signs`);
    - `QUEUED` for `405` whose message names the merge queue and not the words of the refusal for `workflows`, without
      a sign of a merge; `REFUSAL` (`http_<status>`) for every other refusing status without such a sign - also one
      whose message quotes the refusal's words among others -, which the executor records only after it read that the
      pull request is not merged (`executor._record`);
    - `UNCLEAR` for everything else: a `200` that is not all of the merge, a refusal beside a sign of a merge
      (`contradictory_answer`), the rate limit, a moved base, a `5xx`. Unclear never leads to a write more or a
      recorded result: the executor reads the pull request's merge state before anything else (`executor._retried`)."""
    found = body.get("message")
    message = found if isinstance(found, str) else ""  # only GitHub's own text, never a nested object made text
    if status == 200:
        sha = body.get("sha")
        whole = body.get("merged") is True and isinstance(sha, str) and SHA.fullmatch(sha) is not None
        refusing = _WORKFLOWS_WORDS.search(message) is not None or QUEUE in message.lower()
        return Classed(MERGED, sha) if whole and not refusing else Classed(UNCLEAR, "invalid_answer")
    return _unclear(status, body, rate_limited) or _refusal(status, message)


def _unclear(status: int, body: Mapping[str, Any], rate_limited: bool) -> Classed | None:
    """`merge_class` of an answer other than `200` that is no refusal of GitHub as a whole: a status that refuses
    nothing (`5xx`, `201`), a refusal beside a sign of a merge, or GitHub's rate limit; None for a refusal."""
    if status not in REFUSED:
        return Classed(UNCLEAR, f"http_{status}")
    if _merge_signs(body):
        return Classed(UNCLEAR, "contradictory_answer")
    if status == 403 and rate_limited:
        return Classed(UNCLEAR, "rate_limited")
    return None


def _refusal(status: int, message: str) -> Classed:
    """`merge_class` of a refusal of GitHub without a sign of a merge, by its message."""
    lowered = message.lower()
    if workflows_refusal(message):
        return Classed(LACKING)
    if status in (405, 409) and BASE_MOVED in lowered:
        return Classed(UNCLEAR, "base_moved")
    if status == 405 and QUEUE in lowered and _WORKFLOWS_WORDS.search(message) is None:  # beside the refusal: none
        return Classed(QUEUED)
    return Classed(REFUSAL, f"http_{status}")


def enqueue_class(done: Mapping[str, Any]) -> str:
    """The one class of GitHub's answer to the enqueue mutation, decided before anything else is done with it:
    `ENQUEUED_CLASS` only without any error (`errors` absent, null or an empty list) and with GitHub's queue entry
    (`data.enqueuePullRequest.mergeQueueEntry.id` a non-empty string); `LACKING` only when the whole answer is the
    refusal for `workflows` (`enqueue_refused_for_workflows`); `UNCLEAR` for everything else, which the writer settles
    with one read of the pull request (`AppWriter._settled`) and never writes again."""
    errors = done.get("errors")
    if errors is None or errors == []:
        data = done.get("data")
        enqueued = data.get("enqueuePullRequest") if isinstance(data, dict) else None
        entry = enqueued.get("mergeQueueEntry") if isinstance(enqueued, dict) else None
        ident = entry.get("id") if isinstance(entry, dict) else None
        return ENQUEUED_CLASS if isinstance(ident, str) and ident else UNCLEAR
    return LACKING if enqueue_refused_for_workflows(done) else UNCLEAR


def _removed(done: Mapping[str, Any], entry: str | None) -> bool:
    """Whether GitHub's answer to the dequeue mutation says that it took out exactly `entry`, the queue entry read right
    before: no error (`errors` absent, null or an empty list) and `data.dequeuePullRequest.mergeQueueEntry.id` names it.
    Any other answer, also one without errors, proves nothing: the request stays enqueued (`AppWriter.dequeue`)."""
    if done.get("errors") not in (None, []):
        return False
    data = done.get("data")
    dequeued = data.get("dequeuePullRequest") if isinstance(data, dict) else None
    found = dequeued.get("mergeQueueEntry") if isinstance(dequeued, dict) else None
    return entry is not None and isinstance(found, dict) and found.get("id") == entry


def enqueue_refused_for_workflows(done: Mapping[str, Any]) -> bool:
    """Whether GitHub's answer to the enqueue mutation is unambiguously its refusal for the missing permission
    `workflows` (`AppWriter._send`): a non-empty list of errors each of which is such a refusal
    (`workflows_refusal`), and no enqueue data beside them (`data` absent or null, or `enqueuePullRequest` absent or
    null). An answer that mixes this refusal with another error, an item that is no object, or one that also carries a
    queue entry, any other data or a malformed `enqueuePullRequest` (`{}`, `false`, `0`, `[]`, `""`) is unclear: it
    never leads to the one write more with `WORKFLOWS`."""
    errors = done.get("errors")
    if not isinstance(errors, list) or not errors:
        return False
    if not all(_enqueue_refusal(item) for item in errors):
        return False
    data = done.get("data")
    # only an absent field or an explicit null is no enqueue data: `{}`, `false`, `0`, `[]` or `""` is malformed data
    if data is None:
        return True
    return isinstance(data, dict) and set(data) <= {"enqueuePullRequest"} and data.get("enqueuePullRequest") is None


def _enqueue_refusal(item: object) -> bool:
    """Whether one GraphQL error is wholly GitHub's refusal of the enqueue for the missing permission `workflows`: an
    object whose `message` is that refusal as a whole, bare or in GitHub's GraphQL form (`workflows_refusal` with
    `graphql`), that names no path or exactly the field `enqueuePullRequest` (`ENQUEUE_PATHS`), and whose `type`, when
    it names one, is a refusal's (`REFUSAL_TYPES`). An error of another field (`dequeuePullRequest`), of a type that
    says something else (`NOT_FOUND`, `RATE_LIMITED`) or with a malformed path is not, whatever its message."""
    if not isinstance(item, dict) or not workflows_refusal(item.get("message"), graphql=True):
        return False
    return item.get("path") in ENQUEUE_PATHS and item.get("type") in REFUSAL_TYPES


def _merge_signs(body: Mapping[str, Any]) -> bool:
    """Whether an answer of the merge call carries a sign of a merge: `merged` other than absent, null or the literal
    false - `0`, `0.0` or `""` are signs too, not false by equality (Review 2 of #4187 at 515e2272) -, or a commit SHA
    (`sha`, `merge_commit_sha`); such an answer is never a refusal as a whole."""
    merged = body.get("merged")
    if merged is not None and merged is not False:
        return True
    return any(isinstance(body.get(name), str) and SHA.fullmatch(body[name]) for name in ("sha", "merge_commit_sha"))


RATE_LIMIT_STATUSES = frozenset({403, 429})
"""The statuses GitHub answers its primary or secondary rate limit with."""


def _rate_limited(answer: httpx.Response) -> bool:
    """A `403` or `429` of GitHub's primary or secondary rate limit, which refuses nothing about the merge. Any other
    status - a `422` that refuses the enqueue, say - is GitHub's answer to the call whatever its headers tell of the
    quota, so it keeps its status and cause (Review 2 of #4445 at 3f45d4e5, finding 5)."""
    if answer.status_code not in RATE_LIMIT_STATUSES:
        return False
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
