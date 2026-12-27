"""Device request `github.connect` (05-runner.md section 11.4, ADR-015, 04-crypto.md section 4.4, KOR-25, KOR-47).

The body (`contracts/requests/github.connect.request.json`, `parse_request`) may hold `token` (an existing GitHub
token: a GitHub CLI login or a personal access token; without it a device flow runs) or `app` (the device flow of
the named app: `oauth_app` or `github_app`, KOR-65; not together with `token`),
`identity_id` (the record of the requesting user to fill), `org_id` (the operator's account as the company account of
that organization, ADR-078 section 7; a team organization's company account is its GitHub App, ADR-681),
`signing_key` (also an own signing key) and `release_wg` (store the connection released to this workgroup as well:
the workgroup of the task whose operation waits for it, KONZEPT E-72 point 1B, ADR-636; ignored for a company
account); IDs are UUIDv7 text. Any other key or form is `upstream_error`, a token that
is not printable ASCII up to 4096 characters `token_invalid`.

**Where the connection goes (KOR-47, ADR-078 section 1).** Without `org_id` the checked account is stored for the
requesting user (`connect_store.store`: the named record, else the primary record when it holds the same GitHub
account or there is none, else a new record) and the answer is `{step:"done", login, scopes, source, identity_id}`;
a named record that is missing or not the user's is `credential_missing`. With `org_id` the device first checks in
its verified membership log that it acts in that organization and is assigned to one of its workgroups
(`credential_missing` otherwise: it could never read the organization's records) and that the requesting user is an
active admin of it (`upstream_error` otherwise: the hub admits such requests from admins only, so this is a forged or
outdated one). Only the operator's account is a company account a device answers (`operator.for_org`, ADR-078
section 7, below); for any other organization a person's token is no company account (ADR-681), so the request ends
`flow_unavailable` right after these checks - before any call to GitHub: no device code, no token read or checked,
no signing key, nothing remembered. For the operator's organization it stores **nothing** and answers
`{step:"done", login, scopes, source, body}` with the credential body (`contracts/credentials/github.json`), which
the admin's client seals under the organization's key; the answer is end-to-end encrypted to that admin like every
response, and the body is cleared from memory once sent. `identity_id` and `token` are ignored for a company account
(the admin's client chooses the record; the body is the operator's token), and no company token is minted, so none
is remembered for an organization (`revoke.remember`).

**Signing key (ADR-078 section 5).** With `signing_key: true`, after the account is checked, the device creates an
Ed25519 key (`github.signing`) and registers it with `POST /user/ssh_signing_keys` `{title: "agent.dfx.swiss
<date>", key}`: success puts `signing_key {alg, seed, public, github_key_id}` into the body and adds
`signing:"registered"` to the answer; `403`/`404` (classic scope `write:ssh_signing_key` missing, or a GitHub App
token) are `signing:"scope_missing"`, another refusal `signing:"refused"` - the connection is stored either way;
without a new key a reconnect of the same account keeps the previous version's key (`connect_store`);
network errors, `5xx` and rate limits end the connect like the other GitHub calls (`upstream_unreachable`). A user
of `OPERATOR_GITHUB_USERS` gets `signing:"refused"` without a request: a key in the operator's account is only
created for an admin of its organization. The seed is never logged.

**Which device flow** (KOR-65, ADR-077, ADR-015 addendum): the **OAuth App** (`GITHUB_OAUTH_CLIENT_ID`, scopes
`OAUTH_SCOPES`) is preferred when it is set up - its token reaches every repository the account can reach, like the
GitHub CLI's (own account, forks, organisations; an organisation that restricts OAuth Apps asks its owners for
approval, which the next step of a held operation links). Otherwise the **GitHub App** (`GITHUB_CLIENT_ID`), whose
token reaches only repositories of owners where the App is installed. A flow that is not set up on this device is
`flow_unavailable` (the device does not announce `github.device_flow` then, `sync.ws.features`, so the web does not
offer it).

**Token** (no `GITHUB_CLIENT_ID` needed): `GET <GITHUB_API_URL>/user` with the token: `401` -> `token_refused`
(revoked or unknown), `403` naming an SSO requirement -> `sso_required`, network errors and `5xx` ->
`upstream_unreachable`, anything else -> `upstream_error`. The scopes are the header `X-OAuth-Scopes` (a classic
token); without the header the token is fine-grained (or a GitHub App user token) and has `scopes: []`. A classic
token with neither `repo` nor `public_repo` is `scope_missing`. Then the credential is stored as in step 5 below with
`source: "token"` and the answer is `done` with `source:"token"`.

**Device flow** (body `{}`):

1. `POST <GITHUB_WEB_URL>/login/device/code` with the public client ID of the GitHub App (`GITHUB_CLIENT_ID`); a
   network error or `5xx` is tried again after `DEVICE_CODE_DELAYS` (2 s, then 8 s: three attempts, the first two
   waits of the operation pipeline's backoff), then `upstream_unreachable` (KOR-16: the request has no effect a user
   sees - an unused device code expires - so one lost connection must not end the connect);
2. response 1 `{step:"device_code", user_code, verification_uri, expires_in}` (no secret: the device code stays here);
3. poll `POST /login/oauth/access_token` every `interval` seconds until the flow's end (`expires_in` and the request's
   15 minutes): `authorization_pending` -> keep polling, `slow_down` -> the interval GitHub names (at least 5 s
   more), `expired_token` -> `timeout`, `access_denied` and every other error -> `upstream_error`; network errors and
   `5xx` are polled again up to `UNREACHABLE_LIMIT` times in a row, then `upstream_unreachable`;
4. `GET <GITHUB_API_URL>/user` with the token (`login`, `id`);
5. credential `github {token, login, user_id, scopes, created_at, source[, signing_key]}` (`source: "device_flow"`)
   under the owner's `CK`, written as this device while answering the request (`connect_store`, `credentials.cache.
   put`); a read or write lost in transport (`hub_unreachable`) is sent again after `RESPOND_DELAYS` like a response
   (KOR-18: the user has already confirmed the code, so one lost request must not discard the connection), the write
   with the same record bytes, so it never stores a second version;
6. response 2 `done` with `source:"device_flow"` (final).

A user approved for the operator's GitHub account (KOR-27, ADR-053, `github.operator.approved`) skips steps 1-3: the
operator's token file is read, checked with step 4 (scopes from `X-OAuth-Scopes`, as far as GitHub names them) and
stored with step 5 (`source: "operator"`, KOR-47); the only response is `done` (final) - the web client takes `done`
as the first response as well. An unusable file is `credential_missing`; log lines of this way carry
`source=operator`. The same way serves an admin's company connect for `OPERATOR_GITHUB_ORG` on a platform device
(`operator.for_org`, ADR-078 section 7): the operator's token becomes the answered body with `source:"operator"`.

Failures end with `{step:"failed", code}` (final): `flow_unavailable` (the asked device flow is not set up on this
device, or an `org_id` that is not the operator's organization), `upstream_error`, `upstream_unreachable`, `timeout`,
`token_invalid` (an access token that is not printable ASCII up to 4096 characters), `token_refused`, `scope_missing`,
`sso_required`, `credential_missing` (this device holds no `CK` of the owner) - the codes of
`contracts/requests/objects.json`. The token is never logged or answered. A failure of a GitHub call is logged with
its step (`device_code`, `poll`, `user`, `signing_key`), the error kind and, for a transport error, its class
(`cause`), so the phase of a lost connection is visible; a success is logged with its `source`, the organization of a
company account (`org=`), the scopes and the signing outcome.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.encoding import b64u_encode
from agent_runner.github import connect_store, operator, ops, revoke, signing
from agent_runner.github.client import (
    TOKEN_RE,
    GitHubClient,
    GitHubError,
    GitHubResponse,
    GitHubSettings,
    settings_for,
)
from agent_runner.orgs.book import book_for
from agent_runner.orgs.db import session
from agent_runner.requests.service import Flow
from agent_runner.sessions.records import time_text
from agent_runner.sync.http import HubRefusal, HubTransportError

GRANT_TYPE = "urn:ietf:params:oauth:grant-type:device_code"
USER_CODE_RE = re.compile(r"^[A-Z0-9-]{4,16}$")
VERIFICATION_RE = re.compile(
    r"^(https://[!-~]{1,2040}|http://(127\.0\.0\.1|localhost)(:[0-9]{1,5})?(/[!-~]{0,2000})?)$"
)
DEVICE_CODE_RE = re.compile(r"^[!-~]{1,256}$")
LOGIN_RE = re.compile(r"^[A-Za-z0-9-]{1,39}$")
SCOPE_RE = re.compile(r"^[a-z0-9:_-]{1,64}$")
MAX_EXPIRES = 3600
DEFAULT_INTERVAL = 5
SLOW_DOWN_STEP = 5
MAX_INTERVAL = 120
UNREACHABLE_LIMIT = 5
MAX_SCOPES = 64
DEVICE_CODE_DELAYS = (2, 8)
"""Seconds before the second and the third attempt of `POST /login/device/code`."""
TRANSIENT = frozenset({"unreachable", "server_error"})
APPS = ("oauth_app", "github_app")
OAUTH_SCOPES = "repo workflow"
"""`repo`: every repository the account can reach, public and private; `workflow`: commits that add or change files
under `.github/workflows` (GitHub refuses them without it)."""


def flow_app(settings: GitHubSettings, app: str | None = None) -> tuple[str, str, str | None] | None:
    """`(app, client_id, scope)` of the device flow `app` (None: the preferred one), or None when it is not set up."""
    chosen = app if app is not None else ("oauth_app" if settings.oauth_client_id is not None else "github_app")
    if chosen == "oauth_app":
        return None if settings.oauth_client_id is None else (chosen, settings.oauth_client_id, OAUTH_SCOPES)
    return None if settings.client_id is None else (chosen, settings.client_id, None)


class ConnectFailed(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def _code(error: GitHubError) -> str:
    return "upstream_unreachable" if error.retryable else "upstream_error"


def _detail(step: str, error: GitHubError) -> str:
    """`step=<step> kind=<kind>[ status=<n>][ cause=<class>]` of a failed GitHub call (no secret)."""
    parts = [f"step={step}", f"kind={error.kind}"]
    if error.status is not None:
        parts.append(f"status={error.status}")
    if error.cause:
        parts.append(f"cause={error.cause}")
    return " ".join(parts)


def _failed(step: str, error: GitHubError) -> ConnectFailed:
    return ConnectFailed(_code(error), _detail(step, error))


async def start(flow: Flow, web: GitHubClient, client_id: str, scope: str | None = None) -> GitHubResponse:
    """`POST /login/device/code`, tried again after a transient failure (`DEVICE_CODE_DELAYS`)."""
    form = {"client_id": client_id} if scope is None else {"client_id": client_id, "scope": scope}
    attempt = 0
    while True:
        try:
            return await web.web_form("/login/device/code", form)
        except GitHubError as error:
            if error.kind not in TRANSIENT or attempt == len(DEVICE_CODE_DELAYS):
                raise _failed("device_code", error) from None
            flow.service.line(
                f"github_connect retry request_id={flow.id} attempt={attempt + 1} {_detail('device_code', error)}"
            )
            await flow.sleep(DEVICE_CODE_DELAYS[attempt])
            attempt += 1


def _seconds(value: object, default: int | None = None) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 1:
        return value
    if default is not None and value is None:
        return default
    raise ConnectFailed("upstream_error")


def _device_code(data: object) -> tuple[str, str, str, int, int]:
    """`(device_code, user_code, verification_uri, expires_in, interval)` of GitHub's answer."""
    if not isinstance(data, dict):
        raise ConnectFailed("upstream_error")
    device_code, user_code, uri = data.get("device_code"), data.get("user_code"), data.get("verification_uri")
    if not (
        isinstance(device_code, str)
        and DEVICE_CODE_RE.fullmatch(device_code)
        and isinstance(user_code, str)
        and USER_CODE_RE.fullmatch(user_code)
        and isinstance(uri, str)
        and VERIFICATION_RE.fullmatch(uri)
    ):
        raise ConnectFailed("upstream_error")
    expires = min(_seconds(data.get("expires_in")), MAX_EXPIRES)
    interval = min(_seconds(data.get("interval"), DEFAULT_INTERVAL), MAX_INTERVAL)
    return device_code, user_code, uri, expires, interval


def scopes(value: object) -> list[str]:
    """The granted scopes (`scope` is comma separated; GitHub App user tokens have none)."""
    if not isinstance(value, str):
        return []
    found = [item.strip() for item in value.split(",") if item.strip()]
    return sorted({item for item in found if SCOPE_RE.fullmatch(item)})[:MAX_SCOPES]


async def poll(flow: Flow, web: GitHubClient, client_id: str, grant: tuple[str, int, int]) -> dict[str, Any]:
    """Poll until GitHub issues the token (its answer object) or the flow ends (`ConnectFailed`); `grant` is
    `(device_code, interval, expires_in)`."""
    device_code, interval, expires = grant
    end = flow.service.clock() + min(expires, flow.remaining())
    form = {"client_id": client_id, "device_code": device_code, "grant_type": GRANT_TYPE}
    unreachable = 0
    while True:
        await flow.sleep(interval)
        if flow.service.clock() > end:
            raise ConnectFailed("timeout")
        try:
            answer = await web.web_form("/login/oauth/access_token", form)
        except GitHubError as error:
            unreachable += 1
            if not error.retryable or unreachable > UNREACHABLE_LIMIT:
                raise _failed("poll", error) from None
            continue
        unreachable = 0
        data = answer.data if isinstance(answer.data, dict) else {}
        error_code = data.get("error")
        if error_code is None and "access_token" in data:
            return data
        if error_code == "authorization_pending":
            continue
        if error_code == "slow_down":
            named = data.get("interval")
            step = named if isinstance(named, int) and not isinstance(named, bool) else interval + SLOW_DOWN_STEP
            interval = min(max(step, interval + SLOW_DOWN_STEP), MAX_INTERVAL)
            continue
        if error_code == "expired_token":
            raise ConnectFailed("timeout")
        raise ConnectFailed("upstream_error")


SCOPES_HEADER = "x-oauth-scopes"
REPO_SCOPES = frozenset({"repo", "public_repo"})
BODY_KEYS = frozenset({"token", "app", "identity_id", "org_id", "signing_key", "release_wg"})
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")
SIGNING_PATH = "/user/ssh_signing_keys"
SIGNING_TITLE = "agent.dfx.swiss"
SIGNING_SCOPE_STATUSES = frozenset({403, 404})


@dataclass(frozen=True)
class Request:
    """The checked body of `github.connect`."""

    token: str | None = None
    app: str | None = None
    identity_id: str | None = None
    org_id: str | None = None
    signing_key: bool = False
    release_wg: str | None = None


@dataclass(frozen=True)
class Account:
    """A checked GitHub account: its token, login, account ID, scopes, the way it was connected and whether this
    device minted the token (device flow)."""

    token: str
    login: str
    user_id: int
    scopes: list[str]
    source: str
    minted: bool = False


def parse_request(body: dict[str, Any]) -> Request:
    """The body of the request (module docstring); `ConnectFailed` for anything else."""

    def invalid() -> ConnectFailed:
        return ConnectFailed("upstream_error", "step=request kind=body")

    app = body.get("app")
    if set(body) - BODY_KEYS or ("token" in body and "app" in body) or ("app" in body and app not in APPS):
        raise invalid()
    for name in ("identity_id", "org_id", "release_wg"):
        if name in body and not (isinstance(body[name], str) and UUID_RE.fullmatch(body[name])):
            raise invalid()
    if not isinstance(body.get("signing_key", False), bool):
        raise invalid()
    token = body.get("token")
    if "token" in body and (not isinstance(token, str) or not TOKEN_RE.fullmatch(token)):
        raise ConnectFailed("token_invalid", "step=request kind=token")
    return Request(
        token, app, body.get("identity_id"), body.get("org_id"), body.get("signing_key", False), body.get("release_wg")
    )


async def _user(client: GitHubClient) -> tuple[str, int, GitHubResponse]:
    """`GET /user`: the login, the account ID and the answer (its headers carry the scopes of a classic token)."""
    answer = await client.request("GET", "/user")
    data = answer.data if isinstance(answer.data, dict) else {}
    login, user_id = data.get("login"), data.get("id")
    if not isinstance(login, str) or not LOGIN_RE.fullmatch(login):
        raise ConnectFailed("upstream_error")
    try:
        return login, ops.integer(user_id), answer
    except GitHubError:
        raise ConnectFailed("upstream_error") from None


async def _operator_account(flow: Flow) -> Account:
    """The operator's token (KOR-27, `github.operator`) checked with `GET /user`. An unusable file is
    `credential_missing` (its reason is logged by `read_token`)."""
    settings = settings_for(flow.context)
    state = operator.state_for(flow.context)
    try:
        token = await operator.token(flow.context.config.operator_github_token_file, state, flow.service.line)
    except operator.Unusable as unusable:
        raise ConnectFailed("credential_missing", f"step=operator_file reason={unusable.reason}") from None
    async with settings.client(token, flow.user) as api:
        try:
            login, user_id, answer = await _user(api)
        except GitHubError as error:
            raise _failed("user", error) from None
    return Account(token, login, user_id, scopes(answer.headers.get(SCOPES_HEADER)), "operator")


async def _device_flow(flow: Flow, app: str | None) -> Account:
    """The device flow of `app` (None: the preferred one) up to the checked account."""
    settings = settings_for(flow.context)
    chosen = flow_app(settings, app)
    if chosen is None:
        flow.service.line(f"github_connect client_id_missing app={app or 'preferred'}")
        raise ConnectFailed("flow_unavailable", f"step=request kind=app app={app or 'preferred'}")
    name, client_id, scope = chosen
    flow.service.line(f"github_connect device_flow request_id={flow.id} app={name}")
    async with settings.client(None) as web:
        started = await start(flow, web, client_id, scope)
        device_code, user_code, uri, expires, interval = _device_code(started.data)
        await flow.respond(
            {"step": "device_code", "user_code": user_code, "verification_uri": uri, "expires_in": expires}
        )
        issued = await poll(flow, web, client_id, (device_code, interval, expires))
    token = issued.pop("access_token", None)
    if not isinstance(token, str) or not TOKEN_RE.fullmatch(token):
        raise ConnectFailed("token_invalid")
    async with settings.client(token, flow.user) as api:
        try:
            login, user_id, _answer = await _user(api)
        except GitHubError as error:
            raise _failed("user", error) from None
    return Account(token, login, user_id, scopes(issued.get("scope")), "device_flow", minted=True)


async def _token(flow: Flow, token: str) -> Account:
    """An existing token checked with `GET /user`."""
    async with settings_for(flow.context).client(token, flow.user) as api:
        try:
            login, user_id, answer = await _user(api)
        except GitHubError as error:
            if error.kind == "unauthorized":
                raise ConnectFailed("token_refused", _detail("user", error)) from None
            if error.sso:
                raise ConnectFailed("sso_required", _detail("user", error)) from None
            raise _failed("user", error) from None
    header = answer.headers.get(SCOPES_HEADER)
    granted = scopes(header)
    if header is not None and not REPO_SCOPES & set(granted):
        raise ConnectFailed("scope_missing", "step=user kind=scopes")
    return Account(token, login, user_id, granted, "token")


async def _check_org(flow: Flow, org: str) -> None:
    """A company connect: this device acts in the organization and is assigned to one of its workgroups, and the
    requesting user is an active admin of it, in the verified membership log."""
    book = book_for(flow.context)
    async with session(flow.context.pool) as conn:
        await book.ensure_loaded(conn)
    log = book.log(org)
    if log is None or not log.state.device_wgs(flow.context.identity.device.device_id):
        raise ConnectFailed("credential_missing", "step=request kind=org reason=not_assigned")
    if not log.state.is_admin(flow.user):
        raise ConnectFailed("upstream_error", "step=request kind=org reason=not_admin")


async def _signing(flow: Flow, account: Account) -> tuple[str, dict[str, Any] | None]:
    """Create an Ed25519 signing key and register it for the account: `(outcome, signing_key of the body)`."""
    seed = signing.new_seed()
    public = signing.public_line(seed, "")
    title = f"{SIGNING_TITLE} {time_text(flow.service.sync.wall())[:10]}"
    async with settings_for(flow.context).client(account.token, flow.user) as api:
        try:
            answer = await api.request("POST", SIGNING_PATH, body={"title": title, "key": public})
        except GitHubError as error:
            if error.retryable:
                raise _failed("signing_key", error) from None
            outcome = "scope_missing" if error.status in SIGNING_SCOPE_STATUSES else "refused"
            flow.service.line(
                f"github_connect signing request_id={flow.id} outcome={outcome} {_detail('signing_key', error)}"
            )
            return outcome, None
    key: dict[str, Any] = {"alg": "ssh-ed25519", "seed": b64u_encode(seed), "public": public}
    found = answer.data.get("id") if isinstance(answer.data, dict) else None
    if isinstance(found, int) and not isinstance(found, bool) and found >= 1:
        key["github_key_id"] = found
    return "registered", key


def _body(flow: Flow, account: Account, key: dict[str, Any] | None) -> dict[str, Any]:
    """The credential body of `contracts/credentials/github.json`."""
    body: dict[str, Any] = {
        "token": account.token,
        "login": account.login,
        "user_id": account.user_id,
        "scopes": account.scopes,
        "created_at": time_text(flow.service.sync.wall()),
        "source": account.source,
    }
    if key is not None:
        body["signing_key"] = key
    return body


async def _store(flow: Flow, body: dict[str, Any], request: Request, account: Account) -> str:
    """Store the body for the requesting user (`connect_store.store`, released to `request.release_wg` as well); the
    record ID of the identity."""
    token = body["token"]
    try:
        stored = await connect_store.store(
            flow,
            body,
            request.identity_id,
            replace_primary=account.source == "operator",
            release_wg=request.release_wg,
        )
    except CredentialUnavailable as unavailable:
        flow.service.line(f"github_connect store_failed reason={unavailable.reason} code={unavailable.code}")
        code = "credential_missing" if unavailable.reason in {"key_missing", "missing"} else "upstream_error"
        raise ConnectFailed(code) from None
    except HubRefusal as refusal:
        raise ConnectFailed(
            "upstream_error", f"step=store kind=hub status={refusal.status} error={refusal.code}"
        ) from None
    except HubTransportError as error:
        raise ConnectFailed("upstream_unreachable", f"step=store kind=hub {error.describe()}") from None
    finally:
        body.clear()
    if account.minted:  # this device minted the token through the device flow: it revokes it on disconnect (KOR-40)
        await revoke.remember(flow.context, flow.user, token)
    return stored


async def _account(flow: Flow, request: Request, by_operator: bool) -> Account:
    if by_operator:
        return await _operator_account(flow)
    if request.token is None:
        return await _device_flow(flow, request.app)
    return await _token(flow, request.token)


async def _connected(flow: Flow, request: Request, by_operator: bool) -> tuple[dict[str, Any], str]:
    """Check the account, register a signing key when asked for and store or hand over the body: the final answer
    and the source."""
    account = await _account(flow, request, by_operator)
    outcome: str | None = None
    key: dict[str, Any] | None = None
    if request.signing_key and by_operator and request.org_id is None:
        outcome = "refused"  # a key in the operator's account only for an admin of its organization (ADR-078 §5)
    elif request.signing_key:
        outcome, key = await _signing(flow, account)
    body = _body(flow, account, key)
    answer: dict[str, Any] = {"step": "done", "login": account.login, "scopes": account.scopes}
    answer["source"] = account.source
    if request.org_id is not None:  # only the operator's account (`connect`), never minted here
        answer["body"] = body  # the device stores nothing; the admin's client seals it (ADR-078 section 1)
    else:
        answer["identity_id"] = await _store(flow, body, request, account)
    if outcome is not None:
        answer["signing"] = outcome
    return answer, account.source


async def connect(flow: Flow) -> None:
    by_operator = False
    org = ""
    try:
        request = parse_request(flow.body)
        if request.org_id is not None:
            org = f" org={request.org_id}"
            await _check_org(flow, request.org_id)
            by_operator = operator.for_org(flow.context, request.org_id)
            if not by_operator:  # a person's account is no company account (ADR-681): nothing reaches GitHub
                raise ConnectFailed("flow_unavailable", "step=request kind=org reason=not_operator")
        else:
            by_operator = operator.approved(flow.context, flow.user)
        answer, source = await _connected(flow, request, by_operator)
    except ConnectFailed as failed:
        detail = f" {failed.detail}" if failed.detail else ""
        shown = " source=operator" if by_operator else ""
        flow.service.line(f"github_connect failed request_id={flow.id} code={failed.code}{shown}{org}{detail}")
        if by_operator:
            operator.state_for(flow.context).failures += 1
        await flow.respond({"step": "failed", "code": failed.code}, final=True)
        return
    shown = ",".join(answer["scopes"]) or "-"
    signing_part = f" signing={answer['signing']}" if "signing" in answer else ""
    flow.service.line(f"github_connect done request_id={flow.id} source={source}{org} scopes={shown}{signing_part}")
    if by_operator:
        operator.state_for(flow.context).connects += 1
    try:
        await flow.respond(answer, final=True)
    finally:
        found = answer.get("body")
        if isinstance(found, dict):
            found.clear()
