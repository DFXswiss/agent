"""What the tests of the Git mirror share: an upstream of local bare repositories made with the real `git`, a running
mirror and a client of its HTTP API. The answers are read with the runner's own wire code (`gitwire`)."""

from __future__ import annotations

import http.client
import io
import json
import os
import ssl
import subprocess
import time
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_gitmirror import settings as settings_module
from agent_gitmirror import ticket
from agent_gitmirror.service import Service
from agent_gitmirror.settings import PREFIX, Settings
from agent_runner.github import gitobj, gitsend, gitwire

REPO = "acme/widgets"
SIGNING_KEY = bytes(range(32))
HUB_KEY = Ed25519PrivateKey.from_private_bytes(SIGNING_KEY).public_key().public_bytes_raw()
WAIT_SECONDS = 30.0
LIMIT = 10_000_000


def git(*args: str, cwd: Path, data: bytes = b"") -> str:
    """The output of the real `git`, with nothing of the machine's configuration."""
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(cwd),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": "/dev/null",
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    return subprocess.run(["git", *args], cwd=cwd, input=data, check=True, capture_output=True, env=env).stdout.decode()


class Upstream:
    """Bare repositories in a directory, which stand for GitHub."""

    def __init__(self, root: Path) -> None:
        self.root = root

    def path(self, repo: str = REPO) -> Path:
        return self.root / f"{repo}.git"

    def create(self, repo: str = REPO) -> str:
        """A repository with one commit on `main`; its SHA."""
        self.path(repo).mkdir(parents=True)
        git("init", "--bare", "-q", "-b", "main", cwd=self.path(repo))
        return self.branch("main", {"README.md": "first\n"}, repo=repo)

    def commit(self, files: Mapping[str, str], *parents: str, repo: str = REPO) -> str:
        """A commit of the flat tree `files` that no ref names."""
        path, lines = self.path(repo), []
        for name, text in files.items():
            blob = git("hash-object", "-w", "--stdin", cwd=path, data=text.encode()).strip()
            lines.append(f"100644 blob {blob}\t{name}\n")
        tree = git("mktree", cwd=path, data="".join(lines).encode()).strip()
        named = [part for parent in parents for part in ("-p", parent)]
        return git("commit-tree", tree, *named, "-m", f"commit {uuid.uuid4()}", cwd=path).strip()

    def branch(self, name: str, files: Mapping[str, str], *parents: str, repo: str = REPO) -> str:
        """A commit at the head of the branch `name`."""
        sha = self.commit(files, *parents, repo=repo)
        self.ref(f"refs/heads/{name}", sha, repo=repo)
        return sha

    def ref(self, name: str, sha: str | None, *, repo: str = REPO) -> None:
        """Move, force or (None) delete a ref."""
        git("update-ref", *(["-d", name] if sha is None else [name, sha]), cwd=self.path(repo))


def environ(root: Path, upstream: str, **changes: str) -> dict[str, str]:
    """The environment of a mirror in `root` on free ports."""
    named = {
        "HUB_KEY": HUB_KEY.hex(),
        "ROOT": str(root),
        "REPOS": REPO,
        "UPSTREAM": upstream,
        "LISTEN": "127.0.0.1:0",
        "METRICS_LISTEN": "127.0.0.1:0",
    }
    return {PREFIX + name: value for name, value in (named | changes).items()}


def settings(root: Path, upstream: str, **changes: str) -> Settings:
    return settings_module.load(environ(root, upstream, **changes))


def until(true: Callable[[], object], what: str) -> None:
    """Wait for something another thread does."""
    deadline = time.monotonic() + WAIT_SECONDS
    while not true():
        assert time.monotonic() < deadline, f"not reached: {what}"
        time.sleep(0.02)


@dataclass(frozen=True)
class Answer:
    status: int
    body: bytes
    headers: Mapping[str, str] = field(default_factory=dict)

    @property
    def error(self) -> object:
        return json.loads(self.body).get("error")


def payload(use: str = ticket.FETCH, repo: str = REPO, *, life: int = 600, **changes: Any) -> dict[str, Any]:
    """The payload of a valid ticket, with `changes`."""
    made: dict[str, Any] = {"v": 1, "use": use, "repo": repo, "exp": int(time.time()) + life}
    if use != ticket.SYNC:
        made |= {"device": str(uuid.uuid4()), "op": str(uuid.uuid4())}
    if use in (ticket.SESSION_WRITE, ticket.SESSION_READ):
        made |= {name: str(uuid.uuid4()) for name in ("org", "wg", "task", "session")}
    return made | changes


@dataclass(frozen=True)
class Made:
    """A commit no repository holds yet: its ID and its objects as a pack takes them, the commit last."""

    sha: str
    objects: list[tuple[str, bytes]]

    @property
    def ids(self) -> list[str]:
        return [gitobj.object_sha(kind, content) for kind, content in self.objects]

    @property
    def pack(self) -> bytes:
        return gitsend.pack(self.objects)


def commit_of(files: Mapping[str, str], *parents: str, message: str = "") -> Made:
    """A commit of the flat tree `files`."""
    blobs = {name: text.encode() for name, text in sorted(files.items())}
    tree = b"".join(b"100644 %b\0%b" % (name.encode(), _raw("blob", data)) for name, data in blobs.items())
    head = [f"tree {_raw('tree', tree).hex()}", *(f"parent {parent}" for parent in parents)]
    who = "Test <test@example.com> 1800000000 +0000"
    text = "\n".join([*head, f"author {who}", f"committer {who}", "", message or f"commit {uuid.uuid4()}"]).encode()
    found = [("blob", data) for data in dict.fromkeys(blobs.values())]
    return Made(gitobj.object_sha("commit", text), [*found, ("tree", tree), ("commit", text)])


def _raw(kind: str, content: bytes) -> bytes:
    return bytes.fromhex(gitobj.object_sha(kind, content))


@dataclass
class Bench:
    """A running mirror and its client."""

    service: Service
    upstream: Upstream
    context: ssl.SSLContext | None = None

    def ask(
        self, method: str, path: str, body: bytes | None = None, headers: Mapping[str, str] | None = None
    ) -> Answer:
        port = self.service.main.server_port
        connection = (
            http.client.HTTPConnection("127.0.0.1", port, timeout=WAIT_SECONDS)
            if self.context is None
            else http.client.HTTPSConnection("localhost", port, timeout=WAIT_SECONDS, context=self.context)
        )
        try:
            connection.request(method, path, body, dict(headers or {}))
            response = connection.getresponse()
            return Answer(response.status, response.read(), dict(response.getheaders()))
        finally:
            connection.close()

    def post(self, path: str, body: bytes, signed: str | None, headers: Mapping[str, str] | None = None) -> Answer:
        given = {} if signed is None else {"Authorization": f"Bearer {signed}"}
        return self.ask("POST", path, body, given | dict(headers or {}))

    def upload_pack(
        self,
        body: bytes,
        *,
        repo: str = REPO,
        signed: str | None = "",
        headers: Mapping[str, str] | None = None,
    ) -> Answer:
        """`POST git-upload-pack` with a fresh ticket, or with `signed` (None: without one)."""
        given = ticket.sign(SIGNING_KEY, payload(repo=repo.lower())) if signed == "" else signed
        named = {"Git-Protocol": "version=2", "Content-Type": "application/x-git-upload-pack-request"}
        return self.post(f"/{repo}.git/git-upload-pack", body, given, named | dict(headers or {}))

    def fetch(self, shas: Sequence[str], *, filtered: str | None = None, depth: int | None = 1, **more: Any) -> Answer:
        return self.upload_pack(gitwire.fetch_request(shas, filtered=filtered, depth=depth), **more)

    def signal(self, repo: str = REPO) -> None:
        """Send the hub's signal and wait until its fetch ended."""
        before = self.synced("signal", repo)
        signed = ticket.sign(SIGNING_KEY, payload(ticket.SYNC, repo))
        answer = self.post("/v1/sync", json.dumps({"repo": repo}).encode(), signed)
        assert (answer.status, answer.body) == (202, b'{"status":"queued"}')
        until(lambda: self.synced("signal", repo) > before, "the fetch after the signal")

    def synced(self, trigger: str, repo: str = REPO, result: str = "ok") -> float:
        return self.service.metrics.value("gitmirror_sync_total", repo=repo, trigger=trigger, result=result)

    def refs(self, repo: str = REPO) -> dict[str, str]:
        """The refs of the mirror's own repository."""
        lines = git("for-each-ref", "--format=%(refname) %(objectname)", cwd=self.service.store.path(repo)).splitlines()
        return {name: sha for name, _, sha in (line.partition(" ") for line in lines)}


def objects(answer: Answer) -> dict[str, tuple[str, bytes]]:
    """The objects of a fetch answer by their ID, the pack checked as the runner checks it."""
    assert answer.status == 200, answer.body
    assert answer.headers["Content-Type"] == "application/x-git-upload-pack-result"
    pack = io.BytesIO()
    count = gitwire.unframed(io.BytesIO(answer.body), pack)
    found = {sha: (kind, data) for sha, kind, data in gitwire.entries(memoryview(pack.getvalue()), limit=LIMIT)}
    assert len(found) == count
    return found
