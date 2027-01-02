"""Test kit of the CFP-01 runner suites: pack tars as the work VM helper writes them, a double of the Cloudflare API
(project, upload token, asset store, deployments, rollback, every request recorded) and of the real address for the
smoke test over one httpx transport, Cloudflare Pages tokens sealed in their owner's `cred` scope, and the work VMs
an executor finds."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import tarfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from agent_runner import sealfile
from agent_runner.crypto.ids import uuid7
from agent_runner.workvm.jobs import WorkVmError
from tests.platform.runner.credentials.kit import ALICE, Env, make_record, pid

Json = dict[str, Any]
KIND = "cloudflare_pages"
ORG = pid("a/org")
WG = pid("a/wg/default")
OTHER_WG = pid("a/wg/one")
TOKEN = "CFPAGES-token-double-0123456789"
ACCOUNT = "fedcba9876543210fedcba9876543210"
JWT_EXP = 4102444800
"""The `exp` of the double's upload JWT (2100-01-01): it does not expire unless a test moves `client.wall`."""
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOiA0MTAyNDQ0ODAwfQ.c2lnbmF0dXJlLW9mLXRoZS1kb3VibGU"
"""An upload JWT whose payload is `{"exp": 4102444800}`."""
PROJECT = "app-prd"
DEPLOYMENT = "8f1c2b3a-4d5e-4f60-8a7b-9c0d1e2f3a4b"
PREVIOUS = "1a2b3c4d-5e6f-4a7b-8c9d-0e1f2a3b4c5d"
DOMAIN = "app.example.test"
COMMIT = "0123456789abcdef0123456789abcdef01234567"
BUNDLE = (
    b'------formdata-undici-0001\r\nContent-Disposition: form-data; name="metadata"\r\n\r\n'
    b'{"main_module":"functionsWorker.js"}\r\n------formdata-undici-0001\r\n'
    b'Content-Disposition: form-data; name="functionsWorker.js"; filename="functionsWorker.js"\r\n'
    b"Content-Type: application/javascript+module\r\n\r\nexport default {};\r\n------formdata-undici-0001--\r\n"
)
BUILD: dict[str, bytes] = {
    "index.html": b"<!doctype html><title>app</title>",
    "static/js/main.1a2b.js": b"console.log('new build');",
    "static/css/main.css": b"body{}",
    "_headers": b"/static/*\n  Cache-Control: max-age=31536000\n",
    "_redirects": b"/old /new 301\n",
    "_routes.json": b'{"version":1,"include":["/static/*"],"exclude":[]}',
}
FUNCTIONS: dict[str, bytes] = {
    "_worker.bundle": BUNDLE,
    "functions-filepath-routing-config.json": b'{"routes":[],"baseURL":"/"}',
    "_routes.json": b'{"version":1,"include":["/*"],"exclude":[]}',
}


def pack(
    path: Path,
    files: Mapping[str, bytes],
    *,
    excluded: list[str] | None = None,
    extra: Mapping[str, bytes] | None = None,
) -> Path:
    """A pack tar of `workvm-job pack` holding `files` (and `extra` members its listing does not name)."""
    listing = {"files": sorted(files), "excluded": excluded or [], "executable": []}
    # sealed below a task's scratch directory, as the work VM shell writes it (`sealfile`)
    with sealfile.open_write(path) as out, tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as archive:
        data = json.dumps(listing).encode()
        head = tarfile.TarInfo(".workvm-pack.json")
        head.size = len(data)
        archive.addfile(head, io.BytesIO(data))
        for name, content in sorted({**files, **(extra or {})}.items()):
            member = tarfile.TarInfo(name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    return path


@dataclass
class WorkVmsDouble:
    """What the executor uses of `WorkVms`: `pack_into` (the directories of the session's VM) and `deps.scratch`."""

    scratch: Path
    dirs: dict[str, dict[str, bytes]] = field(default_factory=dict)
    excluded: dict[str, list[str]] = field(default_factory=dict)
    error: str | None = None
    error_name: str | None = None
    packed: list[str] = field(default_factory=list)
    vms: list[str] = field(default_factory=lambda: ["wvm-0000000a"])
    """The VM the session works in at each pack (the last one repeats)."""

    @property
    def deps(self) -> Any:
        return type("Deps", (), {"scratch": self.scratch})()

    async def pack_into(self, _session: Any, root: str, out: Path, *, of: str | None = None) -> str:
        vm = self.vms[min(len(self.packed), len(self.vms) - 1)]
        self.packed.append(root)
        if of not in (None, vm):
            raise WorkVmError("workvm_not_running")
        if self.error is not None:
            raise WorkVmError(self.error, self.error_name)
        if root not in self.dirs:
            raise WorkVmError("workvm_sync_failed")
        pack(out, self.dirs[root], excluded=self.excluded.get(root))
        return vm


ENDINGS = (
    ("/check-missing", "check_missing"),
    ("/assets/upload", "upload"),
    ("/upsert-hashes", "upsert"),
    ("/upload-token", "upload_token"),
    ("/rollback", "rollback"),
    ("/deployments", "deploy"),
)
"""The request stage by the end of its path (a deployment's own path is `status`, any other the project)."""


@dataclass
class Cloudflare:
    """The Cloudflare API as far as the two operations use it, and the real address of the project."""

    project: Json = field(
        default_factory=lambda: {
            "name": PROJECT,
            "subdomain": f"{PROJECT}.pages.dev",
            "domains": [f"{PROJECT}.pages.dev", DOMAIN],
            "production_branch": "main",
            "canonical_deployment": {"id": PREVIOUS},
        }
    )
    stored: set[str] = field(default_factory=set)
    """The asset keys the account holds already."""
    uploaded: dict[str, Json] = field(default_factory=dict)
    upserted: list[str] = field(default_factory=list)
    stages: list[tuple[str, str]] = field(default_factory=lambda: [("deploy", "success")])
    """The `latest_stage` of the deployment at creation and at each later read (the last one repeats)."""
    deployed: list[dict[str, Any]] = field(default_factory=list)
    """The multipart fields and files of every deployment."""
    answers: dict[str, tuple[int, Any]] = field(default_factory=dict)
    """A stage's answer instead of its normal one (`project`, `upload_token`, `check_missing`, `upload`, `upsert`,
    `deploy`, `status`, `rollback`)."""
    raises: dict[str, BaseException] = field(default_factory=dict)
    site: dict[str, bytes] = field(default_factory=dict)
    """What the real address serves (path -> content); a missing path is a 404."""
    site_status: int = 200
    requests: list[tuple[str, str, dict[str, str]]] = field(default_factory=list)
    """`(method, url, headers)` of every request."""
    reads: int = 0

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append((request.method, url, dict(request.headers)))
        host = request.url.host
        if host != "api.cloudflare.com":
            return self._site(request)
        stage = self._stage(request)
        if stage in self.raises:
            raise self.raises[stage]
        if stage in self.answers:
            status, body = self.answers[stage]
            return (
                httpx.Response(status, content=body) if isinstance(body, bytes) else httpx.Response(status, json=body)
            )
        jwt = stage in ("check_missing", "upload", "upsert")
        wanted = f"Bearer {JWT if jwt else TOKEN}"
        if request.headers.get("authorization") != wanted:
            return _envelope(403, None, "Authentication error")
        answer: httpx.Response = getattr(self, "_" + stage)(request)
        return answer

    def _stage(self, request: httpx.Request) -> str:
        path = request.url.path
        for end, stage in ENDINGS:
            if path.endswith(end):
                return stage
        return "status" if "/deployments/" in path else "project"

    def _project(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path == f"/client/v4/accounts/{ACCOUNT}/pages/projects/{PROJECT}"
        return _envelope(200, self.project)

    def _upload_token(self, _request: httpx.Request) -> httpx.Response:
        return _envelope(200, {"jwt": JWT})

    def _check_missing(self, request: httpx.Request) -> httpx.Response:
        hashes = json.loads(request.content)["hashes"]
        return _envelope(200, [key for key in hashes if key not in self.stored])

    def _upload(self, request: httpx.Request) -> httpx.Response:
        for item in json.loads(request.content):
            assert item["base64"] is True
            self.uploaded[item["key"]] = item
            self.stored.add(item["key"])
        return _envelope(200, None)

    def _upsert(self, request: httpx.Request) -> httpx.Response:
        self.upserted = json.loads(request.content)["hashes"]
        return _envelope(200, None)

    def _deployment(self, stage: tuple[str, str]) -> Json:
        return {
            "id": DEPLOYMENT,
            "url": f"https://8f1c2b3a.{PROJECT}.pages.dev",
            "aliases": [f"https://preview.{PROJECT}.pages.dev"],
            "environment": "production",
            "latest_stage": {"name": stage[0], "status": stage[1]},
        }

    def _deploy(self, request: httpx.Request) -> httpx.Response:
        if not request.headers.get("content-type", "").startswith("multipart/form-data; boundary="):
            # Cloudflare documents the request as multipart/form-data (wrangler sends FormData); any other form is
            # refused, so a deployment without a special file cannot pass the double by accident
            return _envelope(400, None, "The request must be multipart/form-data")
        self.deployed.append(multipart(request))
        return _envelope(200, self._deployment(self.stages[0]))

    def _status(self, request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith(f"/deployments/{DEPLOYMENT}")
        self.reads += 1
        return _envelope(200, self._deployment(self.stages[min(self.reads, len(self.stages) - 1)]))

    def _rollback(self, request: httpx.Request) -> httpx.Response:
        target = request.url.path.rsplit("/", 2)[-2]
        return _envelope(200, {**self._deployment(("deploy", "success")), "id": target})

    def _site(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.lstrip("/") or "index.html"
        if self.site_status != 200:
            return httpx.Response(self.site_status)
        if path not in self.site:
            return httpx.Response(404)
        return httpx.Response(200, content=self.site[path])

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handle)

    def api_paths(self) -> list[str]:
        return [url.split("/client/v4", 1)[1] for _method, url, _h in self.requests if "/client/v4" in url]


def _envelope(status: int, result: Any, error: str | None = None) -> httpx.Response:
    errors = [] if error is None else [{"code": 10000, "message": error}]
    return httpx.Response(status, json={"success": error is None, "errors": errors, "messages": [], "result": result})


def multipart(request: httpx.Request) -> dict[str, Any]:
    """The fields (text) and files (bytes) of a multipart request."""
    request.read()
    boundary = request.headers["content-type"].split("boundary=", 1)[1].encode()
    found: dict[str, Any] = {}
    for part in request.content.split(b"--" + boundary)[1:-1]:
        head, _sep, body = part.removeprefix(b"\r\n").removesuffix(b"\r\n").partition(b"\r\n\r\n")
        name = head.split(b'name="', 1)[1].split(b'"', 1)[0].decode()
        found[name] = body if b"filename=" in head else body.decode()
    return found


def key_of(content: bytes, path: str) -> str:
    from agent_runner.cfpages import files  # noqa: PLC0415 - the module under test

    return files.asset_key(content, path)


def sha(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def b64(content: bytes) -> str:
    return base64.b64encode(content).decode()


def token_body(*, wgs: list[str] | None = None, projects: list[str] | None = None, **changes: Any) -> Json:
    body: Json = {"api_token": TOKEN, "account_id": ACCOUNT, "projects": projects or [PROJECT, "app-stg"]}
    if wgs is not None:
        body["use"] = {"wgs": wgs}
    body.update(changes)
    return body


def store(env: Env, body: Json, *, owner: str = ALICE, author: str = "alice", version: int = 1, epoch: int = 1) -> str:
    """Put a sealed `cloudflare_pages` record of `owner` on the rig's hub; its record ID."""
    record_id = uuid7()
    env.hub.records[(owner, KIND)] = make_record(
        body, owner=owner, kind=KIND, author=author, record_id=record_id, version=version, epoch=epoch
    )
    return record_id


async def forget(env: Env) -> None:
    async with env.pool.connection() as conn:
        await conn.execute("DELETE FROM runner.credential_cache")
