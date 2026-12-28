"""Test kit of the RUN-10 suites: the operation pipeline of RUN-07 with this area's executors and pre-checks, the
GitHub double (DBL-02) seeded with a repository that has an executable, a binary file and a symbolic link, and a guest
whose file endpoints are the real ``agent_guest.files`` code on a temporary workspace per session (the test user is
the session user). The pipeline is installed in the daemon context, as `pipeline_for` does in production, so the
commit pre-check reaches the guest."""

from __future__ import annotations

import asyncio
import base64
import copy
import io
import os
from collections.abc import AsyncIterable, Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar, Protocol

import httpx
import pytest

from agent_guest import files
from agent_guest.state import Session
from agent_runner.credentials.cache import _store
from agent_runner.crypto import context as crypto_context
from agent_runner.crypto.encoding import b64u_encode
from agent_runner.github import dispatch_facts, signing
from agent_runner.github.client import GitHubClient, GitHubError, GitHubOptions
from agent_runner.github.executors import EXECUTORS
from agent_runner.github.op_prechecks import PRECHECKS
from agent_runner.guestlink.errors import GuestRefused
from agent_runner.operations import records
from agent_runner.operations.pipeline import install
from agent_runner.orgs.db import session
from agent_runner.orgs.keys import store_scope_key

from ..credentials.kit import ALICE, CLIENT_ID, ck, github_body, make_record
from ..operations.kit import OKit, OpGuest, setup
from ..reconcile.rig import Rig, scope_key, standard_world
from .conftest import PUBLIC, REPO, TOKEN, seed

BINARY = bytes(range(256))
USER_SEED = bytes(range(32))
"""The signing seed of the acting user's record `octo-user` (FIX-03; not a secret: a test value)."""
STATUS = {"path_invalid": 400, "request_invalid": 400, "not_found": 404, "state_conflict": 409, "size_exceeded": 413}


def user_signing_key(seed_bytes: bytes = USER_SEED) -> dict[str, Any]:
    """The signing key of a GitHub record (`signing_key` of the body)."""
    return {"alg": "ssh-ed25519", "seed": b64u_encode(seed_bytes), "public": signing.public_line(seed_bytes, "agent")}


def world() -> dict[str, Any]:
    """The RUN-09 world; `main` of `octo-org/hello` has three more files: `run.sh` (100755), `logo.bin` (binary) and
    `link` (a symbolic link to `README.md`); `octo-user` has the signing key `USER_SEED` registered (FIX-03: commits
    are signed)."""
    data = copy.deepcopy(seed())
    data["users"][0]["ssh_signing_keys"] = [signing.public_line(USER_SEED, "agent")]
    main = data["repositories"][0]["branches"][0]
    main["commits"].append(
        {
            "message": "Add more files.",
            "files": {
                "run.sh": {"content": "echo run\n", "mode": "100755"},
                "logo.bin": {"base64": base64.b64encode(BINARY).decode()},
                "link": {"target": "README.md"},
            },
        }
    )
    return data


@dataclass
class FilesGuest(OpGuest):
    """A guest whose `files/import` and `files/export` run `agent_guest.files` on `root/<session>/work`."""

    root: Path = Path("/nonexistent")
    imports: list[tuple[str, str, bool]] = field(default_factory=list)
    exports: list[tuple[str, str, list[str] | None]] = field(default_factory=list)
    export_override: Callable[[Callable[[bytes], Awaitable[object]]], str] | None = None
    import_answer: dict[str, Any] | None = None
    # Sizes of the pieces of every streamed import (a list per import; bytes bodies are not streamed).
    import_chunks: list[list[int]] = field(default_factory=list)
    changes: list[tuple[str, str]] = field(default_factory=list)
    """The imports of changes (HOT-52 stage 4)."""
    takes_changes: bool = True

    def session(self, sid: str) -> Session:
        work = self.root / sid / "work"
        work.mkdir(parents=True, exist_ok=True)
        return Session(sid, os.getuid(), "0" * 64, "working", str(work), None, "2026-11-21T10:00:00.000Z")

    def work(self, sid: str) -> Path:
        return Path(self.session(sid).workspace)

    async def import_files(
        self,
        sid: str,
        directory: str,
        data: bytes | AsyncIterable[bytes],
        *,
        replace: bool = False,
        size: int | None = None,
        changes: bool = False,
    ) -> dict[str, Any]:
        self._call("import_files", (sid, directory, replace))
        if changes:
            self.changes.append((sid, directory))
        self.imports.append((sid, directory, replace))
        if self.import_answer is not None:
            return self.import_answer
        body = io.BytesIO()
        if isinstance(data, bytes):
            body.write(data)
        else:
            pieces: list[int] = []
            async for chunk in data:
                pieces.append(len(chunk))
                body.write(chunk)
            self.import_chunks.append(pieces)
            # like the guest's Content-Length check
            assert size == body.tell(), (size, body.tell())
        body.seek(0)
        try:
            if changes:
                if not self.takes_changes:
                    raise GuestRefused("files_import", 400, "request_invalid")  # a guest without HOT-52-import-changes
                return files.import_changes(self.session(sid), directory, body)
            return files.import_tar(self.session(sid), directory, body, replace=replace)
        except files.FilesError as error:
            raise GuestRefused("files_import", STATUS[error.code], error.code) from None

    async def export_files(
        self,
        sid: str,
        directory: str,
        write: Callable[[bytes], Awaitable[object]],
        *,
        paths: Sequence[str] | None = None,
    ) -> str:
        self._call("export_files", (sid, directory, paths))
        self.exports.append((sid, directory, None if paths is None else list(paths)))
        if self.export_override is not None:
            return self.export_override(write)
        try:
            exported = files.export_tar(self.session(sid), directory, paths)
        except files.FilesError as error:
            raise GuestRefused("files_export", STATUS[error.code], error.code) from None
        for chunk in exported.stream:
            await write(chunk)
        return exported.digest


class PublicHost(httpx.AsyncBaseTransport):
    """Sends requests for the double's public https host to its loopback address (what DNS and TLS would do), so the
    tarball redirect to `<public>/codeload/...` reaches the double."""

    def __init__(self, local: str) -> None:
        self.loopback = httpx.URL(local)
        self.public = httpx.URL(PUBLIC)
        self.inner = httpx.AsyncHTTPTransport()

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == self.public.host:
            request.url = request.url.copy_with(scheme="http", host=self.loopback.host, port=self.loopback.port)
        return await self.inner.handle_async_request(request)

    async def aclose(self) -> None:
        """Nothing: every client of the rig shares this transport (unlike the daemon, where each client has its own), so
        one client that ends must not close the connections another client's request is using - two rounds of the
        watch read at the same time (#1156). The rig closes it at its end (`close`)."""

    async def close(self) -> None:
        await self.inner.aclose()


@dataclass
class R10:
    ok: OKit
    guest: FilesGuest
    github: Any
    tmp: Path

    async def session(self, n: int = 1) -> str:
        return await self.ok.session(n)

    async def run(self, sid: str, op_type: str, params: Mapping[str, Any], **kw: Any) -> records.Operation:
        return await self.ok.run(sid, op_type, dict(params), **kw)

    def scratch(self) -> list[str]:
        return sorted(p.name for p in self.tmp.iterdir()) if self.tmp.is_dir() else []

    def journal(self) -> list[str]:
        paths: list[str] = self.github.paths()
        return paths


class Double(Protocol):
    """The GitHub double, or `MockDouble` when a mock transport answers instead."""

    @property
    def url(self) -> str: ...

    def failures(self) -> list[str]: ...

    def clock(self) -> float: ...


class MockDouble:
    """Stands in for the GitHub double when a test installs a mock transport."""

    url = "https://api.mock"

    @staticmethod
    def failures() -> list[str]:
        return []

    @staticmethod
    def clock() -> float:
        return 1_800_000_000.0


def run10(
    dsn: str,
    github: Double,
    root: Path,
    body: Callable[[R10], Awaitable[None]],
    *,
    allowed: Sequence[str] | None = (REPO,),
    guest: FilesGuest | None = None,
    token: str = TOKEN,
    private: bool = False,
    extra: Mapping[str, Any] | None = None,
    keyed: bool = True,
) -> None:
    """The org of the rig is a team organization unless `private` (ADR-113: company accounts act only there).
    `extra`: more fields of the task owner's GitHub record; `keyed`: the record holds the signing key `USER_SEED`
    (FIX-03), False for a person connected without one."""
    extra = {**({"signing_key": user_signing_key()} if keyed else {}), **(extra or {})}
    guest = guest or FilesGuest(root=root / "guest")

    async def main() -> None:
        async with Rig(dsn).env(standard_world(private=private)) as env:
            config = env.context.config
            config.github_client_id = CLIENT_ID
            config.github_api_url = github.url
            config.github_web_url = PUBLIC
            config.tmp_dir = root / "tmp"
            transport = PublicHost(github.url)
            env.context.github_options = GitHubOptions(wall=github.clock, transport=transport)
            found = await setup(env, executors=EXECUTORS, prechecks=PRECHECKS, guest=guest)
            install(env.context, found.pipeline)
            if allowed is not None:  # None: no settings event at all (the defaults)
                await found.settings(list(allowed))
            async with session(env.pool) as conn:
                await _store(conn, ALICE, "github", 1, make_record({**github_body(token=token), **(extra or {})}))
                await store_scope_key(conn, env.sync.storage_key, ("cred", ALICE, 1), ck(), source="wrap")
            try:
                await body(R10(found, guest, github, root / "tmp"))
            finally:
                await transport.close()

    asyncio.run(main())
    assert github.failures() == []


def refused(op: records.Operation) -> str:
    """The code of an operation the runner refused before execution (registered `rejected`; the kit's hub accepts
    everything, so the pipeline ends it `failed` with the local code and answers the session `rejected`)."""
    assert op.answer is not None
    assert op.answer["status"] == "rejected", op.answer
    code: str = op.answer["error"]["code"]
    assert op.error_code == code
    return code


def hub_requested(r: R10, op: records.Operation, head: str) -> None:
    """A `github.merge` the pre-check let through: it answers the hub's merge request of exactly `head` (ADR-1905,
    `merge_answer`, the kit's hub `OpsHub.accepted`); the device merged nothing itself."""
    assert op.state == "succeeded", op.answer
    assert op.result is not None
    assert (op.result["requested"], op.result["state"], op.result["head_sha"]) == (True, "queued", head)
    assert r.ok.hub.merged[-1]["head_sha"] == head


class Links:
    """The hub's links of the task (`hub.pr_link`): the pull requests of `REPO` linked to the task; check H4c of the
    registration decides on them as `agent_hub.operations.dispatch.decide` does (ADR-1259 section 3: no facts
    `params_invalid`; the fact `workflow` `changed` or `new` `rights_denied` with its reason; the tags under the
    registration's epoch, the first that matches, no match `rights_denied` `not_own`; a match without the fact `same`
    `params_invalid`; ADR-1478: the fact `light` of a task that is not `coordinated` `rights_denied`
    `light_not_coordinated`, after the fact `workflow` and before the tags)."""

    REASONS: ClassVar[dict[str, str]] = {"changed": "workflow_changed", "new": "workflow_new"}

    def __init__(self, *numbers: int) -> None:
        self.numbers = set(numbers)
        self.coordinated = False
        """The task has the working mode `coordinator` on while the hub's switch is on (ADR-1478)."""

    def decide(self, body: dict[str, Any]) -> dict[str, Any] | None:
        if body["type"] != dispatch_facts.TYPE or body["local_check"] != "passed":
            return None
        facts = body.get(dispatch_facts.DATA)
        if facts is None:
            return {"state": "rejected", "error_code": "params_invalid"}
        workflow = facts.get(dispatch_facts.WORKFLOW)
        unlit = facts.get(dispatch_facts.LIGHT) is True and not self.coordinated
        reason = self.REASONS.get(workflow) or ("light_not_coordinated" if unlit else None)
        if reason is not None:
            return self.refused(reason)
        mine = set(tags_of(body, *self.numbers)["tags"])
        found = next((item for item in facts["tags"] if item in mine), None)
        if found is None:
            return self.refused("not_own")
        if workflow != dispatch_facts.SAME:
            return {"state": "rejected", "error_code": "params_invalid"}
        return {"state": "accepted", dispatch_facts.DATA: {"tag": found}}

    @staticmethod
    def refused(reason: str) -> dict[str, Any]:
        return {"state": "rejected", "error_code": "rights_denied", dispatch_facts.DATA: {"refused": reason}}


def hub_links(r: R10, *numbers: int, api: int = 4) -> Links:
    """Installs the emulated check H4c (`Links`) and a hub of `limits.api` `api`."""
    links = Links(*numbers)
    r.ok.hub.decider = links.decide
    r.ok.pipeline.env.desired = {"limits": {"api": api}}
    return links


def hub_readies(r: R10) -> None:
    """A hub of `limits.api` 9 that accepts every Ready a registration names (`ready_target` wanted, check H3e of
    WP-29b, ADR-1939): it answers `ready_target` `{accepted: true}` and its own writer marks the draft ready, so the
    device writes nothing; every other registration is accepted as before."""

    def decide(body: Mapping[str, Any]) -> dict[str, Any] | None:
        wanted = body.get("ready_target")
        if isinstance(wanted, Mapping) and wanted.get("wanted") is True:
            return {"state": "accepted", "ready_target": {"accepted": True}}
        return None

    r.ok.hub.decider = decide
    r.ok.pipeline.env.desired = {"limits": {"api": 9}}


def tags_of(body: Mapping[str, Any], *numbers: int) -> dict[str, Any]:
    """`dispatch_pull` the registration `body` names for the pull requests `numbers` of `REPO`."""
    epoch = body[dispatch_facts.DATA]["epoch"]
    key = crypto_context.pr_link_key(scope_key("wg", body["wg_id"], epoch))
    return {"epoch": epoch, "tags": [crypto_context.pr_link_tag(key, REPO, number) for number in numbers]}


def known_user(handle: Callable[[httpx.Request], httpx.Response | None]) -> httpx.MockTransport:
    """A mock transport that answers `GET /user` with the account of the test token (the account check of the
    resolution, KOR-47) and everything else with `handle`."""

    def route(request: httpx.Request) -> httpx.Response:
        if (request.method, request.url.path) == ("GET", "/user"):
            return httpx.Response(200, json={"login": "octo-user", "id": 101})
        found = handle(request)
        assert found is not None
        return found

    return httpx.MockTransport(route)


async def no_fetch(*args: Any) -> int:
    """A Git fetch that brings no blob (stands in for `objects.fetch`): GitHub refused it."""
    return 0


def no_pushes(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub takes no Git push: what a push would carry goes over REST (`gitsend`)."""

    async def refused_push(*_args: Any, **_kw: Any) -> int:
        raise GitHubError("forbidden", status=403)

    monkeypatch.setattr(GitHubClient, "receive_pack_refs", refused_push)


def no_git(monkeypatch: pytest.MonkeyPatch) -> None:
    """GitHub answers nothing over the Git protocol: what the runner reads and writes then is the REST way."""

    async def refused_fetch(*_args: Any, **_kw: Any) -> int:
        raise GitHubError("forbidden", status=403)

    no_pushes(monkeypatch)
    monkeypatch.setattr(GitHubClient, "upload_pack", refused_fetch)


def rest_only(handle: Callable[[httpx.Request], httpx.Response]) -> httpx.MockTransport:
    """A mock transport that refuses every request of the Git protocol and answers everything else with `handle`."""

    def route(request: httpx.Request) -> httpx.Response:
        return httpx.Response(403) if ".git/" in request.url.path else handle(request)

    return httpx.MockTransport(route)


class NoGit:
    """Base of a test's client that answers `request` alone: it keeps nothing and gets nothing over the Git protocol."""

    def holds(self, *_args: Any) -> bool:
        return False

    async def kept(self, *_args: Any) -> bytes | None:
        return None

    async def upload_pack(self, *_args: Any, **_kw: Any) -> int:
        raise GitHubError("forbidden", status=403)


def rest(lines: Sequence[str]) -> list[str]:
    """The requests of a journal GitHub counts against the REST quota: every one but those of the Git protocol."""
    return [line for line in lines if ".git/" not in line]


def writes(lines: Sequence[str]) -> list[str]:
    """The requests of a journal that write: neither a `GET` nor a fetch of the Git protocol, which is a `POST`."""
    return [line for line in lines if not line.startswith("GET") and not line.endswith("/git-upload-pack")]
