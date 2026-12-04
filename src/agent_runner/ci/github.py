"""The controller's calls at GitHub with the GitHub App "agent CI" (decision D-4 as changed on 2026-11-30, spec 16
section 18.4). No GitHub Actions: GitHub only keeps the code and the pull requests.

The app key stays in the controller's account: `app_jwt` signs a short app JWT (RS256, `iat` 60 s back for clock
skew, `exp` 9 minutes ahead, `iss` the app's client ID) and `AppGitHub` exchanges it for an installation token of the
repository's installation (`POST /app/installations/{id}/access_tokens`), kept until 5 minutes before it expires. The
JWT and the tokens are never written anywhere and never leave the controller.

- `app`: `GET /app` with the app JWT -> the app's slug (`app_slug`), which the controller names to the runner for
  the merge gate;
- `open_pulls`: `GET /repos/{repo}/pulls?state=open` -> `Pull(number, head_sha, base_ref, draft)`;
- `definition`: `GET /repos/{repo}/contents/.agent/ci.json?ref=<ref>` -> the file's bytes, None when it is missing
  (`read_definition`; the controller asks for the base branch of the pull request);
- `archive`: `GET /repos/{repo}/tarball/<sha>` (one redirect to codeload, without the token) into a file of the spool
  (mode 0640), at most `ARCHIVE_MAX` bytes;
- `status`: `POST /repos/{repo}/statuses/<sha>` with `state` (`pending`, `success`, `failure`, `error`), `context`,
  `description` (cut to 140 characters) and the optional `target_url`;
- `series`, `listing`, `changes`, `blob`, `released` (HOT-54, ADR-504 sections 6 and 7, `migrations.MigrationGate`):
  the base's `.agent/migrations.json` with its `.agent/migration-ids.json`, the file names of a directory on the base,
  the files of a pull request, the content of one of them (`GET /repos/{repo}/git/blobs/<sha>`, `merge_base.blob`) and
  `released.txt` of a series directory on the base (`agent_runner.github.migration_numbers`).

Permissions (manifest of `setup.py`): Pull requests read, Contents read, Commit statuses write. Every failure is
`GitHubUnavailable(<kind>)`. `GET` answers are kept in one response cache of the app (`cache`), so an unchanged answer
is asked again with `If-None-Match` and its `304` is not counted.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import json
import os
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

from agent_runner.ci.definition import PATH
from agent_runner.ci.repos import DEFAULT_API, CiConfig, Repository
from agent_runner.github import merge_base, migration_numbers, quota
from agent_runner.github.client import GitHubClient, GitHubError, RateGate

SHA = re.compile(r"[0-9a-f]{40}")
REF = re.compile(r"[A-Za-z0-9._/-]{1,255}")
JWT_BACK_S = 60
JWT_AHEAD_S = 540
TOKEN_MARGIN_S = 300.0
ARCHIVE_MAX = 2 * 1024**3
DESCRIPTION_MAX = 140
STATES = frozenset({"pending", "success", "failure", "error"})


class GitHubUnavailable(Exception):
    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


@dataclass(frozen=True)
class Pull:
    number: int
    head_sha: str
    base_ref: str
    draft: bool = False


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def app_jwt(client_id: str, key_pem: bytes, now: float) -> str:
    """The app JWT (module docstring); the key must be an RSA private key in PEM."""
    key = serialization.load_pem_private_key(key_pem, password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        raise ValueError("the app key is not an RSA key")
    header = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claims = {"iat": int(now) - JWT_BACK_S, "exp": int(now) + JWT_AHEAD_S, "iss": client_id}
    payload = _b64(json.dumps(claims, separators=(",", ":")).encode())
    signature = key.sign(f"{header}.{payload}".encode(), padding.PKCS1v15(), hashes.SHA256())
    return f"{header}.{payload}.{_b64(signature)}"


def web_url(api_url: str) -> str:
    """The web host of the API (codeload of a tarball): github.com for GitHub, the same origin for a double."""
    return "https://github.com" if api_url == DEFAULT_API else api_url


def _pull(item: object) -> Pull | None:
    if not isinstance(item, dict):
        return None
    number, head, base = item.get("number"), item.get("head"), item.get("base")
    sha = head.get("sha") if isinstance(head, dict) else None
    ref = base.get("ref") if isinstance(base, dict) else None
    if (
        not isinstance(number, int)
        or isinstance(number, bool)
        or number < 1
        or not isinstance(sha, str)
        or SHA.fullmatch(sha) is None
        or not isinstance(ref, str)
        or REF.fullmatch(ref) is None
    ):
        return None
    return Pull(number, sha, ref, item.get("draft") is True)


async def read_definition(client: GitHubClient, repo: str, ref: str) -> bytes | None:
    """`.agent/ci.json` at `ref` (module docstring, `definition`); also the merge gate's read of the base branch
    (`agent_runner.github.merge`). None when the file is missing; a failure is the client's `GitHubError`."""
    try:
        answer = await client.request("GET", f"/repos/{repo}/contents/{PATH}", params={"ref": ref})
    except GitHubError as error:
        if error.kind == "not_found":
            return None
        raise
    data = answer.data
    content = data.get("content") if isinstance(data, dict) else None
    if not isinstance(content, str) or data.get("encoding") != "base64":
        raise GitHubError("invalid_response", status=answer.status)
    try:
        return base64.b64decode(content, validate=False)
    except (binascii.Error, ValueError):
        raise GitHubError("invalid_response", status=answer.status) from None


@dataclass
class AppGitHub:
    config: CiConfig
    read_key: Callable[[], bytes]
    transport: httpx.AsyncBaseTransport | None = None
    wall: Callable[[], float] = time.time
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    tokens: dict[int, tuple[str, float]] = field(default_factory=dict)
    gate: RateGate = field(default_factory=RateGate)
    cache: quota.ResponseCache = field(default_factory=quota.ResponseCache)

    def _client(self, token: str) -> GitHubClient:
        return GitHubClient(
            api_url=self.config.api_url,
            web_url=web_url(self.config.api_url),
            token=token,
            wall=self.wall,
            sleep=self.sleep,
            gate=self.gate,
            transport=self.transport,
            cache=self.cache,
        )

    def _jwt(self) -> str:
        try:  # client_id is set: the controller runs only when `ready`
            return app_jwt(str(self.config.client_id), self.read_key(), self.wall())
        except (OSError, ValueError, TypeError):
            raise GitHubUnavailable("key_invalid") from None

    async def app_slug(self) -> str:
        """The slug of the app (`GET /app` with the app JWT): the merge gate counts the statuses of `<slug>[bot]`
        (module docstring, `app`)."""
        from agent_runner.ci.setup import SLUG  # noqa: PLC0415 - setup imports this module

        jwt = self._jwt()
        try:
            async with self._client(jwt) as client:
                answer = await client.request("GET", "/app")
        except GitHubError as error:
            raise GitHubUnavailable(error.kind) from None
        slug = answer.data.get("slug") if isinstance(answer.data, dict) else None
        if not isinstance(slug, str) or SLUG.fullmatch(slug) is None:
            raise GitHubUnavailable("invalid_response")
        return slug

    async def token(self, installation_id: int) -> str:
        """An installation token (module docstring)."""
        cached = self.tokens.get(installation_id)
        if cached is not None and cached[1] - TOKEN_MARGIN_S > self.wall():
            return cached[0]
        jwt = self._jwt()
        async with self._client(jwt) as client:
            answer = await client.request("POST", f"/app/installations/{installation_id}/access_tokens")
        data = answer.data
        token, expires = (data.get("token"), data.get("expires_at")) if isinstance(data, dict) else (None, None)
        if not isinstance(token, str) or not token or not isinstance(expires, str):
            raise GitHubError("invalid_response", status=answer.status)
        try:
            until = datetime.fromisoformat(expires.replace("Z", "+00:00")).timestamp()
        except ValueError:
            raise GitHubError("invalid_response", status=answer.status) from None
        self.tokens[installation_id] = (token, until)
        return token

    async def _call(self, repository: Repository, act: Callable[[GitHubClient], Awaitable[Any]]) -> Any:
        if repository.installation_id is None:
            raise GitHubUnavailable("not_installed")
        try:
            token = await self.token(repository.installation_id)
            async with self._client(token) as client:
                return await act(client)
        except GitHubError as error:
            if error.kind == "unauthorized":
                self.tokens.pop(repository.installation_id, None)
            raise GitHubUnavailable(error.kind) from None

    async def open_pulls(self, repository: Repository) -> list[Pull]:
        items = await self._call(
            repository, lambda client: client.items(f"/repos/{repository.repo}/pulls?state=open", max_pages=10)
        )
        return [pull for pull in (_pull(item) for item in items) if pull is not None]

    async def definition(self, repository: Repository, ref: str) -> bytes | None:
        found: bytes | None = await self._call(repository, lambda client: read_definition(client, repository.repo, ref))
        return found

    async def archive(self, repository: Repository, sha: str, target: Path) -> int:
        """The tarball of `sha` into `target` (module docstring); the bytes written."""

        async def fetch(client: GitHubClient) -> int:
            descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
            with os.fdopen(descriptor, "wb") as handle:

                def write(chunk: bytes) -> None:
                    handle.write(chunk)

                return await client.download(f"/repos/{repository.repo}/tarball/{sha}", write, max_bytes=ARCHIVE_MAX)

        try:
            written: int = await self._call(repository, fetch)
        except GitHubUnavailable:
            target.unlink(missing_ok=True)
            raise
        return written

    async def status(
        self,
        repository: Repository,
        sha: str,
        *,
        state: str,
        context: str,
        description: str,
        target_url: str | None = None,
    ) -> None:
        if state not in STATES:
            raise ValueError(state)
        text = description if len(description) <= DESCRIPTION_MAX else description[: DESCRIPTION_MAX - 3] + "..."
        body: dict[str, object] = {"state": state, "context": context, "description": text}
        if target_url is not None:
            body["target_url"] = target_url

        async def post(client: GitHubClient) -> None:
            await client.request("POST", f"/repos/{repository.repo}/statuses/{sha}", body=body)

        await self._call(repository, post)

    async def series(self, repository: Repository, ref: str) -> tuple[migration_numbers.Series, ...]:
        found: tuple[migration_numbers.Series, ...] = await self._call(
            repository, lambda client: migration_numbers.read_series(client, repository.repo, ref)
        )
        return found

    async def listing(self, repository: Repository, ref: str, directory: str) -> tuple[str, ...]:
        found: tuple[str, ...] = await self._call(
            repository, lambda client: migration_numbers.read_listing(client, repository.repo, ref, directory)
        )
        return found

    async def changes(self, repository: Repository, number: int) -> tuple[migration_numbers.Change, ...]:
        found: tuple[migration_numbers.Change, ...] = await self._call(
            repository, lambda client: migration_numbers.read_changes(client, repository.repo, number)
        )
        return found

    async def blob(self, repository: Repository, sha: str) -> bytes:
        found: bytes = await self._call(repository, lambda client: merge_base.blob(client, repository.repo, sha))
        return found

    async def released(self, repository: Repository, ref: str, directory: str) -> migration_numbers.Released:
        found: migration_numbers.Released = await self._call(
            repository, lambda client: migration_numbers.read_released(client, repository.repo, ref, directory)
        )
        return found
