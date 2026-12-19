"""The hub's shared credential provider of the one GitHub App of DFX Agent (ADR-1759 sections 2 to 6).

Only the hub holds and uses the App's signing key for this path (`AGENT_HUB_DFX_APP_KEY`, a key generated for the hub
alone, never a copy of the reader's, a device's or the company record's key). Every DFX GitHub operation of the hub -
the merge writer, the coordination writes and the approval check - takes its token from here.

- **Identity binding** (`verify`): with the App JWT, `GET /app` must name exactly the App of `dfx_app.json` (ID, slug,
  owner) and `GET /app/installations/{id}` the configured installation of that App on the DFX account, of type
  Organization and not suspended. Its granted permissions are kept. A verification older than `VERIFY_SECONDS` is
  stale and is renewed before the next token; any mismatch drops every kept token and refuses every operation until a
  verification passes again (`refusal`).
- **Scope** (`RoleView.client`): an operation of `dfx_app.json`, only for the role it belongs to; only for the DFX
  tenant (`AGENT_HUB_CORE_REPOS_ORG`); only for one of the core repositories (ADR-1137 section 1), although the
  installation covers more; only when the installation grants every permission of the operation at its level (a missing
  one is refused, never silently narrowed). A protected operation (a merge) needs an `Authorization` of exactly that
  repository, pull request and head.
- **Short-lived, least-privilege tokens**: `POST /app/installations/{id}/access_tokens` with `repositories: [<name>]`
  and exactly the operation's `permissions`; GitHub's answer must echo exactly those permissions, the selection
  `selected` and that one repository, and the token must be an installation token (`ghs_`) - anything else
  (`scope_mismatch`, `token_refused`) is never kept or used, so there is no downgrade to a personal token or another
  App. Tokens are kept in memory only, per `TokenKey` (App and role, installation, tenant, repository, permissions), and
  renewed `RENEW_MARGIN_SECONDS` before GitHub's expiry; a 401 drops the token of its key.
- **No raw token leaves the provider**: a caller gets a `ScopedClient`, which sends requests with the token but has no
  attribute, repr or error that holds it. The client sends only below `/repos/<owner>/<name>/` of its repository
  (`cross_repo` otherwise), sends a write only to the paths of its operation (`WRITES`; a ref update through
  `/git/refs` is never one), refuses a commit status named like the approval check outside the role `approval`
  (`approval_forgery`), and sends GraphQL only for an operation that allows it, a mutation only from the fixed texts of
  its operation (`MUTATIONS`); a protected operation sends only its merge (`PUT .../pulls/{number}/merge` with `sha`
  the authorized head) and the two queue mutations of ADR-1471.
- **One quota**: every token of the installation shares one rate limit at GitHub, so the provider keeps one
  `RateGuard` (the reader's rule of ADR-1137 section 3) for every mint and every request of its clients; a rate-limit
  answer holds every operation until the time GitHub names, and nothing is retried here - the callers keep their own
  retry rules (the merge executor never retries an unclear write, ADR-1660 section 4). The merge executor's writer
  sends its requests with its own client (`writer_token`), so the guard holds and observes only its mints.

Every failure is a `DfxAppError` with a `code`, GitHub's status and GitHub's own message at most; no body, header,
key or token. Nothing runs inside an Agent API request: the provider is used by the hub's jobs only (ADR-1191).
"""

from __future__ import annotations

import base64
import hashlib
import re
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

import httpx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.dfx_app import boundary
from agent_hub.dfx_app.identity import LEVELS, Identity, Operation
from agent_hub.http import timing
from agent_hub.pulls.github_app import (
    API_URL,
    API_VERSION,
    MAX_BODY_BYTES,
    TIMEOUT_SECONDS,
    AppCredentials,
    RateGuard,
    _hold_until,
    _json,
    _rest_message,
    app_jwt,
    iso,
)

USER_AGENT = "agent-hub-dfx-app"
VERIFY_SECONDS = 600
"""A verification older than this is stale and is renewed before the next token (`verify`)."""
RENEW_MARGIN_SECONDS = 300
"""A token is renewed this long before GitHub's `expires_at`."""
TOKEN_PREFIX = "ghs_"
"""The prefix of an App installation token; a personal token (`ghp_`, `github_pat_`) or a user token is refused."""
_TOKEN_RE = re.compile(r"ghs_[A-Za-z0-9_.-]{1,4092}")
_SHA_RE = re.compile(r"[0-9a-f]{40}")
_NODE_RE = re.compile(r"[A-Za-z0-9_=-]{1,100}")
"""A GraphQL node ID of a pull request (`PR_kwDO...`)."""
_SEGMENT_RE = re.compile(r"[A-Za-z0-9._-]+")
METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
WRITES: Mapping[str, tuple[tuple[str, re.Pattern[str]], ...]] = {
    "merge": (("PUT", re.compile(r"pulls/([0-9]{1,10})/merge")),),
    "merge.workflows": (("PUT", re.compile(r"pulls/([0-9]{1,10})/merge")),),
    "status.hub": (("POST", re.compile(r"statuses/[0-9a-f]{40}")),),
    "actions.dispatch": (("POST", re.compile(r"actions/workflows/[A-Za-z0-9._-]{1,100}/dispatches")),),
    "actions.runs": (("POST", re.compile(r"actions/runs/[0-9]{1,20}/(?:cancel|rerun|rerun-failed-jobs)")),),
    "pull.comment": (("POST", re.compile(r"issues/[0-9]{1,10}/comments")),),
    "approval.check": (
        ("POST", re.compile(r"check-runs")),
        ("PATCH", re.compile(r"check-runs/[0-9]{1,20}")),
    ),
}
"""The only write paths (below `/repos/<owner>/<name>/`) each operation may send; an operation not named writes
nothing. `tests/platform/hub/dfx_app/test_identity_file.py` keeps this table and `dfx_app.json` in step."""
ENQUEUE = (
    "mutation($id: ID!, $head: GitObjectID!) { enqueuePullRequest(input: {pullRequestId: $id, expectedHeadOid: $head})"
    " { mergeQueueEntry { id } } }"
)
DEQUEUE = "mutation($id: ID!) { dequeuePullRequest(input: {id: $id}) { mergeQueueEntry { id } } }"
"""The queue mutations of the merge writer (ADR-1471); the enqueue only with `head` the authorized head."""
READY = "mutation($id: ID!) { markPullRequestReadyForReview(input: {pullRequestId: $id}) { clientMutationId } }"
DRAFT = "mutation($id: ID!) { convertPullRequestToDraft(input: {pullRequestId: $id}) { clientMutationId } }"
"""The lifecycle mutations of the hub's pull request orchestration (ADR-1661, `prflow.live`)."""
MUTATIONS: Mapping[str, frozenset[str]] = {
    "merge": frozenset({" ".join(ENQUEUE.split()), " ".join(DEQUEUE.split())}),
    "merge.workflows": frozenset({" ".join(ENQUEUE.split()), " ".join(DEQUEUE.split())}),
    "pull.lifecycle": frozenset({" ".join(READY.split()), " ".join(DRAFT.split())}),
}
"""The only GraphQL mutations each operation may send, compared as whole texts with folded whitespace; an operation
not named sends none. No `updateRef`, `createCommitOnBranch` or `mergePullRequest` is ever among them, so no token that
holds `contents: write` moves a ref through GraphQL."""
_MUTATION_RE = re.compile(r"\bmutation\b", re.IGNORECASE)


def _folded(query: str) -> str:
    return " ".join(query.split())


class DfxAppError(Exception):
    """A refusal of the provider or a failed call (module docstring): `code`, GitHub's `status` when there was one,
    `reset_at` (epoch seconds) of a rate limit and GitHub's `message`; never a body, header, key or token."""

    def __init__(
        self, code: str, status: int | None = None, *, reset_at: float | None = None, message: str | None = None
    ) -> None:
        super().__init__(code if status is None else f"{code} ({status})")
        self.code = code
        self.status = status
        self.reset_at = reset_at
        self.message = message


@dataclass(frozen=True)
class DfxAppCredentials:
    """The installation's ID and the hub's own private key of the App (`AGENT_HUB_DFX_APP_*`); the key never prints."""

    installation_id: int
    key: rsa.RSAPrivateKey = field(repr=False)


def fingerprint(key: rsa.RSAPrivateKey) -> str:
    """The key's fingerprint as GitHub shows it on the App's page (`SHA256:` and the base64 of the SHA-256 of the
    public key in DER): the one way a log line or the operator names a key, never the key."""
    der = key.public_key().public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    return "SHA256:" + base64.b64encode(hashlib.sha256(der).digest()).decode("ascii")


@dataclass(frozen=True)
class Authorization:
    """The independent authorization of one protected ref update: the merge executor's request of exactly this
    repository, pull request (its number and, for the merge queue's mutations, its GraphQL node ID) and pinned head
    (ADR-1660). The client sends the merge and the queue's mutations only for exactly these."""

    request_id: str
    repo: str
    number: int
    head_sha: str
    node_id: str | None = None

    def __post_init__(self) -> None:
        if (
            _SHA_RE.fullmatch(self.head_sha) is None
            or self.number <= 0
            or not self.request_id
            or (self.node_id is not None and _NODE_RE.fullmatch(self.node_id) is None)
        ):
            raise DfxAppError("authorization_mismatch")


@dataclass(frozen=True)
class TokenKey:
    """What a kept token is for: the App and the hub component's role (the principal), the installation, the tenant,
    the exact repository and the exact permission set; two keys never share a token, so two roles with the same
    permissions (the merge writer and the lifecycle writes) still hold tokens of their own."""

    app_id: int
    role: str
    installation_id: int
    tenant: str
    repo: str
    permissions: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class _Token:
    value: str = field(repr=False)
    renew_at: float


@dataclass(frozen=True)
class Verified:
    """A passed verification: when, and the permissions the installation grants."""

    at: float
    permissions: Mapping[str, str]


@dataclass(frozen=True)
class Answer:
    """A REST or GraphQL answer the client passes on: the status, the JSON and GitHub's message (`_rest_message`);
    `json` false for a body that is no JSON (an empty one included), `etag` and `link` GitHub's headers of that name
    (empty without one)."""

    status: int
    data: Any
    message: str | None = None
    json: bool = True
    etag: str = ""
    link: str = ""


def _repo_parts(repo: str) -> tuple[str, str]:
    owner, separator, name = repo.partition("/")
    if not separator or _SEGMENT_RE.fullmatch(owner) is None or _SEGMENT_RE.fullmatch(name) is None:
        raise DfxAppError("repo_outside_scope")
    return owner, name


class DfxAppProvider:
    """The provider of one hub process (module docstring). Thread-safe: the hub's jobs run in threads."""

    def __init__(
        self,
        credentials: DfxAppCredentials,
        identity: Identity,
        *,
        repos: Iterable[str],
        tenant: str,
        origin: str,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.time,
        api_url: str = API_URL,
    ) -> None:
        if not boundary.production(origin, identity):
            # real DFX access only on the production hub (ADR-1759 section 0): refused before any request
            raise DfxAppError("environment_refused")
        self._credentials = credentials
        self._app = AppCredentials(identity.app_id, credentials.installation_id, credentials.key)
        self.identity = identity
        self.approval_names = frozenset(name.lower() for name in identity.approval_names)
        self.tenant = tenant
        scope: dict[str, str] = {}
        for repo in repos:
            owner, _name = _repo_parts(repo)
            if owner.lower() != identity.account.lower():
                raise DfxAppError("repo_outside_account")
            scope[repo.lower()] = repo
        self.repos: Mapping[str, str] = scope
        self._clock = clock
        self._http = httpx.Client(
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
        self.guard = RateGuard()
        self._lock = threading.RLock()
        self._tokens: dict[TokenKey, _Token] = {}
        self._verified: Verified | None = None
        self._refusal: str | None = None
        self.key_fingerprint = fingerprint(credentials.key)

    def __repr__(self) -> str:
        return f"DfxAppProvider(app_id={self._app.app_id}, installation_id={self._app.installation_id})"

    # --- the state -------------------------------------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        """The provider's state from memory (no read): `verified` with its time, `refused` with the code, or
        `unverified`; with the App, the installation, the key's fingerprint and the rate guard's state."""
        now = self._clock()
        state = "verified" if self._verified is not None else "refused" if self._refusal is not None else "unverified"
        found: dict[str, Any] = {
            "dfx_app": state,
            "app_id": self._app.app_id,
            "installation_id": self._app.installation_id,
            "key_fingerprint": self.key_fingerprint,
            "quota": self.guard.state(now),
        }
        if self._verified is not None:
            found["verified_at"] = iso(self._verified.at)
        if self._refusal is not None:
            found["code"] = self._refusal
        return found

    def kept_keys(self) -> frozenset[TokenKey]:
        """The keys of the tokens kept now (for the tests of isolation; never the tokens)."""
        with self._lock:
            return frozenset(self._tokens)

    # --- the calls -------------------------------------------------------------------------------------------------

    def _admitted(self) -> None:
        now = self._clock()
        if not self.guard.admits(now):
            raise DfxAppError("throttled", reset_at=self.guard.paused_until(now))

    def _observe(self, headers: httpx.Headers) -> None:
        def number(name: str) -> int | None:
            value = headers.get(name)
            return int(value) if value is not None and value.isdigit() and len(value) <= 15 else None

        remaining, reset = number("x-ratelimit-remaining"), number("x-ratelimit-reset")
        self.guard.limit = number("x-ratelimit-limit") or self.guard.limit
        if remaining is not None and reset is not None:
            self.guard.observe(remaining, float(reset))

    def _send(
        self,
        method: str,
        path: str,
        authorization: str,
        *,
        json: Any = None,
        params: Mapping[str, str | int] | None = None,
        etag: str | None = None,
    ) -> tuple[int, httpx.Headers, bytes]:
        self._admitted()
        headers = {"Authorization": authorization}
        if etag:
            headers["If-None-Match"] = etag
        try:
            with timing.outbound_call():
                response = self._http.request(
                    method,
                    path,
                    headers=headers,
                    json=json,
                    params=dict(params or {}),
                )
        except httpx.TimeoutException:
            raise DfxAppError("timeout") from None
        except httpx.TransportError:
            raise DfxAppError("unreachable") from None
        body = response.content
        if len(body) > MAX_BODY_BYTES:
            raise DfxAppError("invalid_answer", response.status_code)
        self._observe(response.headers)
        until = _hold_until(response.status_code, response.headers, body, self._clock())
        if until is not None and response.status_code in (403, 429):
            self.guard.hold(until)
            raise DfxAppError("rate_limited", response.status_code, reset_at=until, message=_rest_message(body))
        return response.status_code, response.headers, body

    def _app_get(self, path: str) -> tuple[int, Any]:
        status, _headers, body = self._send("GET", path, f"Bearer {app_jwt(self._app, self._clock())}")
        return status, _json(body)

    # --- the identity ----------------------------------------------------------------------------------------------

    def _refuse(self, code: str, status: int | None = None) -> DfxAppError:
        with self._lock:
            self._verified = None
            self._refusal = code
            self._tokens.clear()
        return DfxAppError(code, status)

    def verify(self) -> Verified:
        """Bind the key to the App and the installation of `dfx_app.json` (module docstring); on any mismatch every
        kept token is dropped and every operation refused until a verification passes again."""
        identity = self.identity
        with self._lock:
            status, app = self._app_get("/app")
            if status == 401:
                raise self._refuse("unauthorized", status)
            if status != 200 or not isinstance(app, dict):
                raise DfxAppError("unavailable" if status >= 500 else "invalid_answer", status)
            owner = app.get("owner")
            if (
                app.get("id") != identity.app_id
                or app.get("slug") != identity.slug
                or not isinstance(owner, dict)
                or str(owner.get("login", "")).lower() != identity.owner.lower()
            ):
                raise self._refuse("identity_mismatch", status)
            status, found = self._app_get(f"/app/installations/{self._app.installation_id}")
            if status == 404:
                raise self._refuse("installation_missing", status)
            if status != 200 or not isinstance(found, dict):
                raise DfxAppError("unavailable" if status >= 500 else "invalid_answer", status)
            account = found.get("account")
            permissions = found.get("permissions")
            if (
                found.get("id") != self._app.installation_id
                or found.get("app_id") != identity.app_id
                or not isinstance(account, dict)
                or str(account.get("login", "")).lower() != identity.account.lower()
                or account.get("type") != "Organization"
                or found.get("target_type") != "Organization"
                or not isinstance(permissions, dict)
            ):
                raise self._refuse("installation_mismatch", status)
            if found.get("suspended_at") is not None:
                raise self._refuse("installation_suspended", status)
            verified = Verified(self._clock(), {str(k): str(v) for k, v in permissions.items()})
            self._verified, self._refusal = verified, None
            return verified

    def _fresh(self) -> Verified:
        with self._lock:
            verified = self._verified
            if verified is None or self._clock() - verified.at > VERIFY_SECONDS:
                return self.verify()
            return verified

    # --- the tokens ------------------------------------------------------------------------------------------------

    def role(self, role: str) -> RoleView:
        """The view of one role: it reaches only the operations of `role` (`dfx_app.json`). The hub's start hands each
        component the view of its own role only, so a writer never holds the approval role's operations."""
        if role not in {operation.role for operation in self.identity.operations.values()}:
            raise DfxAppError("role_refused")
        return RoleView(self, role)

    def _client(
        self, role: str, name: str, repo: str, *, tenant: str, authorization: Authorization | None
    ) -> ScopedClient:
        operation, canonical = self._scope(role, name, repo, tenant)
        if operation.protected:
            if authorization is None:
                raise DfxAppError("authorization_missing")
            if authorization.repo.lower() != canonical.lower():
                raise DfxAppError("authorization_mismatch")
        key = self._grant(operation, canonical, tenant)
        return ScopedClient(self, operation, canonical, key, authorization)

    def writer_token(self, name: str, repo: str) -> tuple[str, TokenKey]:
        """A token of the writer's operation `name` for one core repository, for the hub's own merge writer
        (`agent_hub.dfx_app.tokens.HubTokens`, ADR-1759 section 7): only the role `writer`, only the DFX tenant, with
        every check of `RoleView.client` but the client's own path rules, which the merge executor's writer keeps
        itself (the pinned head as GitHub's expected head SHA, ADR-1660). Never offered to another role."""
        operation, canonical = self._scope("writer", name, repo, self.tenant)
        key = self._grant(operation, canonical, self.tenant)
        return self._token(key, canonical, operation.permissions), key

    def _scope(self, role: str, name: str, repo: str, tenant: str) -> tuple[Operation, str]:
        operation = self.identity.operations.get(name)
        if operation is None:
            raise DfxAppError("unknown_operation")
        if operation.role != role:
            raise DfxAppError("role_refused")
        if tenant != self.tenant:
            raise DfxAppError("cross_tenant")
        canonical = self.repos.get(repo.lower())
        if canonical is None:
            raise DfxAppError("repo_outside_scope")
        return operation, canonical

    def _grant(self, operation: Operation, canonical: str, tenant: str) -> TokenKey:
        verified = self._fresh()
        for permission, level in operation.permissions.items():
            if LEVELS.get(verified.permissions.get(permission, ""), 0) < LEVELS[level]:
                raise DfxAppError("permission_missing", message=permission)
        key = TokenKey(
            self._app.app_id,
            operation.role,
            self._app.installation_id,
            tenant,
            canonical.lower(),
            tuple(sorted(operation.permissions.items())),
        )
        self._token(key, canonical, operation.permissions)
        return key

    def _token(self, key: TokenKey, repo: str, permissions: Mapping[str, str]) -> str:
        """The token of `key`, kept or minted. Every use passes here, also of a client made before: while the binding is
        refused nothing is answered, and a stale binding is verified again before a new token is minted."""
        with self._lock:
            if self._refusal is not None:
                raise DfxAppError(self._refusal)
            kept = self._tokens.get(key)
            if kept is not None and self._clock() < kept.renew_at:
                return kept.value
            self._tokens.pop(key, None)
            self._fresh()
            name = _repo_parts(repo)[1]
            status, _headers, body = self._send(
                "POST",
                f"/app/installations/{self._app.installation_id}/access_tokens",
                f"Bearer {app_jwt(self._app, self._clock())}",
                json={"repositories": [name], "permissions": dict(permissions)},
            )
            if status == 401:
                raise DfxAppError("unauthorized", status)
            if status in (403, 404, 422):
                raise DfxAppError(
                    "permission_missing" if status == 422 else "forbidden", status, message=_rest_message(body)
                )
            if status != 201:
                raise DfxAppError("unavailable" if status >= 500 else "refused", status)
            found = _json(body)
            if not isinstance(found, dict):
                raise DfxAppError("invalid_answer", status)
            token, expires = found.get("token"), found.get("expires_at")
            if not isinstance(token, str) or _TOKEN_RE.fullmatch(token) is None:
                raise DfxAppError("token_refused", status)
            if found.get("permissions") != dict(permissions) or found.get("repository_selection") != "selected":
                raise DfxAppError("scope_mismatch", status)
            repositories = found.get("repositories")
            if (
                not isinstance(repositories, list)
                or len(repositories) != 1
                or not isinstance(repositories[0], dict)
                or str(repositories[0].get("full_name", "")).lower() != repo.lower()
            ):
                raise DfxAppError("scope_mismatch", status)
            until = _expires(expires)
            now = self._clock()
            if until is None or until - RENEW_MARGIN_SECONDS <= now:
                raise DfxAppError("invalid_answer", status)
            self._tokens[key] = _Token(token, until - RENEW_MARGIN_SECONDS)
            return token

    def _drop(self, key: TokenKey) -> None:
        with self._lock:
            self._tokens.pop(key, None)

    def drop_if(self, key: TokenKey, token: str) -> None:
        """Forget the token of `key` GitHub refused (`401`), only while it is still the kept one."""
        with self._lock:
            kept = self._tokens.get(key)
            if kept is not None and kept.value == token:
                del self._tokens[key]


def _expires(value: object) -> float | None:
    from agent_hub.pulls.github_app import _instant  # noqa: PLC0415 - the reader's parser of GitHub's times

    return _instant(value)


class RoleView:
    """The operations of one role (`DfxAppProvider.role`)."""

    def __init__(self, provider: DfxAppProvider, role: str) -> None:
        self._provider = provider
        self.role = role

    def __repr__(self) -> str:
        return f"RoleView(role={self.role!r})"

    def client(
        self, operation: str, repo: str, *, tenant: str, authorization: Authorization | None = None
    ) -> ScopedClient:
        """A client of `operation` for `repo` (module docstring, "Scope"); the token is minted or taken here."""
        return self._provider._client(self.role, operation, repo, tenant=tenant, authorization=authorization)


class ScopedClient:
    """The requests of one operation on one repository (module docstring). It holds the key of its token, never the
    token."""

    def __init__(
        self,
        provider: DfxAppProvider,
        operation: Operation,
        repo: str,
        key: TokenKey,
        authorization: Authorization | None,
    ) -> None:
        self._provider = provider
        self.operation = operation
        self.repo = repo
        self._key = key
        self._authorization = authorization

    def __repr__(self) -> str:
        return f"ScopedClient(operation={self.operation.name!r}, repo={self.repo!r})"

    def _rest_path(self, path: str) -> str:
        if (
            not path.startswith("/")
            or any(mark in path for mark in ("?", "#", "//", "%", "\\"))
            or any(segment in (".", "..") for segment in path.split("/"))
        ):
            # a segment `.` or `..` is refused; `base...head` of a comparison is a name, not a step
            raise DfxAppError("path_refused")
        prefix = f"/repos/{self.repo}".lower()
        lowered = path.lower()
        if lowered == prefix:
            return ""
        if lowered.startswith(prefix + "/"):
            return path[len(prefix) + 1 :]
        raise DfxAppError("cross_repo" if lowered.startswith("/repos/") else "path_refused")

    def _check_write(self, method: str, rest: str, body: Any) -> None:
        name = self.operation.name
        for allowed, pattern in WRITES.get(name, ()):
            match = pattern.fullmatch(rest)
            if method == allowed and match is not None:
                break
        else:
            raise DfxAppError("path_refused")
        if self.operation.protected:
            authorization = self._authorization
            if (
                authorization is None
                or int(match.group(1)) != authorization.number
                or not isinstance(body, dict)
                or body.get("sha") != authorization.head_sha
            ):
                raise DfxAppError("authorization_mismatch")
        if (
            name == "status.hub"
            and isinstance(body, dict)
            and str(body.get("context", "")).strip().lower() in self._provider.approval_names
        ):
            raise DfxAppError("approval_forgery")

    def request(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: Mapping[str, str | int] | None = None,
        etag: str | None = None,
    ) -> Answer:
        """One REST request below the client's repository (module docstring); `etag` makes a `GET` conditional
        (`If-None-Match`; GitHub's `304` counts against no budget)."""
        method = method.upper()
        if method not in METHODS:
            raise DfxAppError("path_refused")
        rest = self._rest_path(path)
        if method != "GET":
            self._check_write(method, rest, json)
            etag = None
        return self._sent(method, path, json=json, params=params, etag=etag)

    def graphql(self, query: str, variables: Mapping[str, Any] | None = None) -> Answer:
        """One GraphQL request, only for an operation that allows it, and a mutation only from `MUTATIONS` of its
        operation; a protected operation's queue mutations only for the authorized pull request (`id` its node ID) and
        the enqueue only with `head` the authorized head."""
        if not self.operation.graphql:
            raise DfxAppError("graphql_refused")
        found = dict(variables or {})
        if _MUTATION_RE.search(query) is not None:
            folded = _folded(query)
            if folded not in MUTATIONS.get(self.operation.name, frozenset()):
                raise DfxAppError("graphql_refused")
            authorization = self._authorization
            if self.operation.protected and (
                authorization is None
                or authorization.node_id is None
                or found.get("id") != authorization.node_id
                or (folded == _folded(ENQUEUE) and found.get("head") != authorization.head_sha)
            ):
                raise DfxAppError("authorization_mismatch")
        return self._sent("POST", "/graphql", json={"query": query, "variables": found})

    def _sent(
        self,
        method: str,
        path: str,
        *,
        json: Any = None,
        params: Mapping[str, str | int] | None = None,
        etag: str | None = None,
    ) -> Answer:
        provider = self._provider
        token = provider._token(self._key, self.repo, self.operation.permissions)
        status, headers, body = provider._send(method, path, f"Bearer {token}", json=json, params=params, etag=etag)
        del token
        if status == 401:
            provider._drop(self._key)
            raise DfxAppError("unauthorized", status)
        data = _json(body) if body.strip() else None
        return Answer(
            status,
            data,
            _rest_message(body) if status >= 400 else None,
            json=data is not None or body.strip() == b"null",
            etag=headers.get("etag") or "",
            link=headers.get("link") or "",
        )
