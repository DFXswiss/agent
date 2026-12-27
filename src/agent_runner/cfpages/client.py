"""The requests of `cloudflare.pages_deploy` and `cloudflare.pages_rollback` at the Cloudflare API (ADR-524 section 4;
the Direct Upload flow of wrangler's `pages deploy`, `api/pages/deploy.ts` and `pages/upload.ts`).

With the owner's token (`Authorization: Bearer`, scope "Cloudflare Pages: Edit" of the account):

1. `GET /accounts/{account}/pages/projects/{project}` - the project: its `subdomain`, custom `domains`,
   `production_branch` and the current production deployment (`canonical_deployment`);
2. `GET .../upload-token` -> `{jwt}`, a short-lived token for the asset store (it never leaves this module: a refusal
   carries it as `[hidden]`); a new one is asked for `JWT_MARGIN` before its `exp`, and once more after a `401`/`403`
   of an asset request, which is then repeated;
3. with the JWT: `POST /pages/assets/check-missing {hashes}` -> the keys Cloudflare does not hold yet,
   `POST /pages/assets/upload` with those assets (`[{key, value: base64, metadata: {contentType}, base64: true}]`, in
   buckets of at most `BUCKET_FILES` files and `BUCKET_BYTES` bytes) and `POST /pages/assets/upsert-hashes {hashes}`
   with every key of the deployment;
4. `POST .../deployments` (multipart: `manifest`, `branch`, `commit_hash`, `commit_message`, `commit_dirty` and the
   files `_headers`, `_redirects`, `_worker.bundle`, `functions-filepath-routing-config.json`, `_routes.json`) -> the
   deployment, then `GET .../deployments/{id}` until its stage `deploy` ended;
5. `POST .../deployments/{id}/rollback` for the way back.

Every request has its own `TIMEOUT_SECONDS`, redirects are not followed and only `API` is called. A refusal is
`Refused(status, message, stage=...)` with Cloudflare's first error message as it sent it (the caller removes the
secrets and bounds it); a body that is no Cloudflare envelope is `Refused(status, None)`. A slow or unreachable API
raises `httpx.TimeoutException` / `httpx.TransportError`.

The smoke test (`smoke`) is a plain `GET` of the real address without any credential: `/` must answer 2xx and, when a
probe file is named, its content must be the deployed one (the deployment is live there, not an older one). It tries
`SMOKE_ATTEMPTS` times `SMOKE_PAUSE` apart (a new production deployment reaches the edge within seconds). The deployed
site is the session's, so the device follows a redirect only to `https` on the same host and at most `MAX_REDIRECTS`
times, reads at most `PROBE_LIMIT` bytes of a body (none of `/`) and ends each try after `SMOKE_DEADLINE`.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

from agent_runner.cfpages.access import Token
from agent_runner.httpshare import AsyncClient, tls_context

API = "https://api.cloudflare.com/client/v4"
TIMEOUT_SECONDS = 60.0
BUCKET_FILES = 1000
BUCKET_BYTES = 25 * 1024 * 1024
STATUS_ATTEMPTS = 60
STATUS_PAUSE = 2.0
SMOKE_ATTEMPTS = 12
SMOKE_PAUSE = 5.0
SMOKE_TIMEOUT = 10.0
SMOKE_DEADLINE = 30.0
"""One try of the smoke test ends after this many seconds, however the site answers."""
MAX_REDIRECTS = 3
PROBE_LIMIT = 5 * 1024 * 1024
"""The largest probe file the smoke test reads."""
JWT_MARGIN = 30.0
"""An upload JWT is renewed this many seconds before its `exp`."""
JWT_DEFAULT_SECONDS = 240.0
transport: httpx.AsyncBaseTransport | None = None
"""Tests replace the transport (None: the network)."""
sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
"""Tests replace the pause between status reads and smoke attempts."""
wall: Callable[[], float] = time.time
"""Tests replace the clock of the upload JWT's expiry."""


class Refused(Exception):
    """A non-2xx answer or a body that is no successful Cloudflare envelope: the HTTP status, Cloudflare's first error
    message and the request (`stage`) it answered."""

    def __init__(self, status: int, message: str | None, *, stage: str) -> None:
        super().__init__(status)
        self.status = status
        self.message = message
        self.stage = stage


@dataclass(frozen=True)
class Project:
    name: str
    subdomain: str | None
    domains: list[str]
    production_branch: str | None
    canonical_id: str | None


@dataclass(frozen=True)
class Deployment:
    id: str
    url: str | None
    aliases: list[str]
    environment: str | None
    stage: str | None
    status: str | None


@dataclass(frozen=True)
class Upload:
    key: str
    content_type: str
    data: bytes


def _envelope(response: httpx.Response, stage: str) -> Any:
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise Refused(response.status_code, None, stage=stage)
    if not response.is_success or body.get("success") is not True:
        errors = body.get("errors")
        first = errors[0] if isinstance(errors, list) and errors and isinstance(errors[0], dict) else {}
        message = first.get("message")
        raise Refused(response.status_code, message if isinstance(message, str) else None, stage=stage)
    return body.get("result")


ID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
URL_RE = re.compile(r"https://[!-~]{1,2040}")
HOST_RE = re.compile(r"[a-z0-9.-]{1,253}")


def _strings(value: object, pattern: re.Pattern[str]) -> list[str]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str) and pattern.fullmatch(item)]


def _text(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _url(value: object) -> str | None:
    return value.rstrip("/") if isinstance(value, str) and URL_RE.fullmatch(value) else None


def _id(value: object) -> str | None:
    return value if isinstance(value, str) and ID_RE.fullmatch(value) else None


def deployment_of(result: object, stage: str) -> Deployment:
    """The fields of a deployment object the platform reads (an ID of another form is no deployment)."""
    found = _id(result.get("id")) if isinstance(result, dict) else None
    if found is None or not isinstance(result, dict):
        raise Refused(200, None, stage=stage)
    latest = result.get("latest_stage")
    latest = latest if isinstance(latest, dict) else {}
    return Deployment(
        id=found,
        url=_url(result.get("url")),
        aliases=[alias.rstrip("/") for alias in _strings(result.get("aliases"), URL_RE)],
        environment=_text(result.get("environment")),
        stage=_text(latest.get("name")),
        status=_text(latest.get("status")),
    )


class Api:
    """One use of the token: an HTTP client for the calls of one operation (closed by `async with`)."""

    def __init__(self, token: Token) -> None:
        self._token = token
        self._jwt: str | None = None
        self._jwt_until = 0.0
        self._client = AsyncClient(
            timeout=TIMEOUT_SECONDS,
            transport=transport,
            follow_redirects=False,
            headers={"Accept": "application/json"},
            verify=tls_context(),
        )

    async def __aenter__(self) -> Api:
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self._client.aclose()

    def _project_path(self, project: str) -> str:
        return f"{API}/accounts/{self._token.account_id}/pages/projects/{project}"

    async def _call(self, stage: str, method: str, url: str, *, bearer: str | None = None, **kw: Any) -> Any:
        headers = {"Authorization": f"Bearer {bearer or self._token.token}"}
        response = await self._client.request(method, url, headers=headers, **kw)
        try:
            return _envelope(response, stage)
        except Refused as refused:
            if bearer and refused.message:
                refused.message = refused.message.replace(bearer, "[hidden]")  # the upload JWT never leaves here
            raise

    async def _upload_jwt(self, project: str, *, renew: bool) -> str:
        """The upload JWT: a new one when none is held, when it expires within `JWT_MARGIN` or when `renew`."""
        if renew or self._jwt is None or wall() >= self._jwt_until:
            self._jwt = await self.upload_token(project)
            self._jwt_until = jwt_expiry(self._jwt) - JWT_MARGIN
        return self._jwt

    async def _assets(self, project: str, stage: str, path: str, payload: Any) -> Any:
        """A request of the asset store with the upload JWT; after a `401`/`403` once more with a new JWT (it lives a
        few minutes, and wrangler renews it the same way)."""
        url = f"{API}/pages/assets/{path}"
        try:
            return await self._call(
                stage, "POST", url, bearer=await self._upload_jwt(project, renew=False), json=payload
            )
        except Refused as refused:
            if refused.status not in (401, 403):
                raise
        return await self._call(stage, "POST", url, bearer=await self._upload_jwt(project, renew=True), json=payload)

    async def project(self, project: str) -> Project:
        result = await self._call("project", "GET", self._project_path(project))
        if not isinstance(result, dict) or not isinstance(result.get("name"), str):
            raise Refused(200, None, stage="project")
        canonical = result.get("canonical_deployment")
        subdomain = result.get("subdomain")
        return Project(
            name=result["name"],
            subdomain=subdomain if isinstance(subdomain, str) and HOST_RE.fullmatch(subdomain) else None,
            domains=_strings(result.get("domains"), HOST_RE),
            production_branch=_text(result.get("production_branch")),
            canonical_id=_id(canonical.get("id")) if isinstance(canonical, dict) else None,
        )

    async def upload_token(self, project: str) -> str:
        result = await self._call("upload_token", "GET", f"{self._project_path(project)}/upload-token")
        jwt = result.get("jwt") if isinstance(result, dict) else None
        if not isinstance(jwt, str) or not jwt:
            raise Refused(200, None, stage="upload_token")
        return jwt

    async def missing(self, project: str, keys: Sequence[str]) -> set[str]:
        result = await self._assets(project, "check_missing", "check-missing", {"hashes": list(keys)})
        if not isinstance(result, list):
            raise Refused(200, None, stage="check_missing")
        return {key for key in result if isinstance(key, str)}

    async def upload(self, project: str, uploads: Sequence[Upload]) -> None:
        payload = [
            {
                "key": item.key,
                "value": base64.b64encode(item.data).decode("ascii"),
                "metadata": {"contentType": item.content_type},
                "base64": True,
            }
            for item in uploads
        ]
        await self._assets(project, "upload", "upload", payload)

    async def upsert(self, project: str, keys: Sequence[str]) -> None:
        await self._assets(project, "upsert", "upsert-hashes", {"hashes": list(keys)})

    async def deploy(self, project: str, fields: Mapping[str, str], files: Sequence[tuple[str, bytes]]) -> Deployment:
        """`POST .../deployments` as `multipart/form-data`, also without a file: the fields as text parts (no file
        name), the special files and the Functions as file parts."""
        texts: list[tuple[str, tuple[None, str]]] = [(name, (None, value)) for name, value in fields.items()]
        parts: list[tuple[str, tuple[str, bytes, str]]] = [
            (name, (name, data, "application/octet-stream")) for name, data in files
        ]
        url = f"{self._project_path(project)}/deployments"
        result = await self._call("deploy", "POST", url, files=[*texts, *parts])
        return deployment_of(result, "deploy")

    async def deployment(self, project: str, deployment_id: str) -> Deployment:
        result = await self._call("status", "GET", f"{self._project_path(project)}/deployments/{deployment_id}")
        return deployment_of(result, "status")

    async def settled(self, project: str, deployment: Deployment) -> Deployment:
        """The deployment once a stage failed or the stage `deploy` succeeded, read every `STATUS_PAUSE`; the last
        state read after `STATUS_ATTEMPTS` reads."""
        found = deployment
        for _ in range(STATUS_ATTEMPTS):
            if found.status == "failure" or (found.stage == "deploy" and found.status == "success"):
                return found
            await sleep(STATUS_PAUSE)
            found = await self.deployment(project, deployment.id)
        return found

    async def rollback(self, project: str, deployment_id: str) -> Deployment:
        result = await self._call(
            "rollback", "POST", f"{self._project_path(project)}/deployments/{deployment_id}/rollback"
        )
        return deployment_of(result, "rollback")


def jwt_expiry(jwt: str) -> float:
    """The `exp` of a JWT's payload in seconds since the epoch; a JWT without a readable one counts as valid for
    `JWT_DEFAULT_SECONDS` from now (a `401`/`403` still renews it)."""
    try:
        payload = jwt.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        expiry = claims["exp"]
    except (IndexError, ValueError, TypeError, KeyError):
        return wall() + JWT_DEFAULT_SECONDS
    if type(expiry) not in (int, float):
        return wall() + JWT_DEFAULT_SECONDS
    return float(expiry)


def buckets(items: Sequence[tuple[str, int]]) -> list[list[str]]:
    """The keys in upload requests of at most `BUCKET_FILES` files and `BUCKET_BYTES` bytes (an item larger than that
    is a request of its own), in the given order."""
    found: list[list[str]] = []
    size = 0
    for key, length in items:
        if not found or len(found[-1]) >= BUCKET_FILES or size + length > BUCKET_BYTES:
            found.append([])
            size = 0
        found[-1].append(key)
        size += length
    return found


def commit_message(text: str, limit: int = 384) -> str:
    """At most `limit` bytes of UTF-8 (wrangler's `truncateUtf8Bytes` of the commit message), never a broken
    character."""
    return text.encode("utf-8")[:limit].decode("utf-8", errors="ignore")


@dataclass(frozen=True)
class Smoke:
    url: str | None
    ok: bool
    status: int | None
    attempts: int
    probe: str | None
    matched: bool | None

    def result(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "ok": self.ok,
            "status": self.status,
            "attempts": self.attempts,
            "probe": self.probe,
            "matched": self.matched,
        }


async def _read(client: httpx.AsyncClient, url: str, host: str, limit: int) -> tuple[int | None, bytes | None]:
    """`(status, body)` of a `GET` of `url`: a redirect is followed by hand, at most `MAX_REDIRECTS` times and only
    to `https` on `host` (the deployed site decides where it points; the device never follows it elsewhere, so a
    session cannot make it reach the device's own network); another one is answered with its `3xx` and no body. At
    most `limit` bytes of the body are read - a longer one is no body (None); `limit` 0 reads none. Any HTTP error is
    `(None, None)`, also a `Location` that is no URL (`httpx.InvalidURL`, which httpx raises outside `HTTPError` for a
    status it does not follow itself, such as `300` or `304`)."""
    status: int | None = None
    try:
        for _hop in range(MAX_REDIRECTS + 1):
            async with client.stream("GET", url) as response:
                status = response.status_code
                if not response.is_redirect:
                    body = bytearray()
                    if limit:
                        async for chunk in response.aiter_bytes():
                            body += chunk
                            if len(body) > limit:
                                return status, None
                    return status, bytes(body)
                target = response.url.join(response.headers.get("location", ""))
            if target.scheme != "https" or target.host != host:
                return status, None
            url = str(target)
    except (httpx.HTTPError, httpx.InvalidURL):
        return None, None
    return status, None


async def _attempt(
    client: httpx.AsyncClient, url: str, probe: tuple[str, str] | None, marker: str
) -> tuple[int | None, bool | None]:
    """One try of the smoke test: the status of `/` and, when it is 2xx and a probe is named, whether the probe has
    the deployed content; an address that is no URL answers nothing."""
    try:
        host = httpx.URL(url).host
    except httpx.InvalidURL:
        return None, None if probe is None else False
    status, _body = await _read(client, f"{url}/", host, 0)
    if status is None or not 200 <= status < 300 or probe is None:
        return status, None
    _probe_status, content = await _read(client, f"{url}/{quote(probe[0])}?agent-smoke={marker}", host, PROBE_LIMIT)
    return status, content is not None and hashlib.sha256(content).hexdigest() == probe[1]


async def smoke(url: str, probe: tuple[str, str] | None, marker: str) -> Smoke:
    """The smoke test of the real address `url` (module docstring); `probe` is `(path, sha256)` of a deployed file,
    `marker` makes every probe request a new one for the caches. Each try ends after `SMOKE_DEADLINE` at the latest."""
    status: int | None = None
    matched: bool | None = None
    async with AsyncClient(
        timeout=SMOKE_TIMEOUT, transport=transport, follow_redirects=False, verify=tls_context()
    ) as client:
        for attempt in range(1, SMOKE_ATTEMPTS + 1):
            try:
                status, matched = await asyncio.wait_for(_attempt(client, url, probe, marker), SMOKE_DEADLINE)
            except TimeoutError:
                status, matched = None, None if probe is None else False
            if status is not None and 200 <= status < 300 and (probe is None or matched):
                return Smoke(url, True, status, attempt, None if probe is None else probe[0], matched)
            if attempt < SMOKE_ATTEMPTS:
                await sleep(SMOKE_PAUSE)
    return Smoke(url, False, status, SMOKE_ATTEMPTS, None if probe is None else probe[0], matched)


def manifest(entries: Mapping[str, str]) -> str:
    """The `manifest` field: `{"/<path>": key}`."""
    return json.dumps({f"/{path}": key for path, key in entries.items()}, separators=(",", ":"))
