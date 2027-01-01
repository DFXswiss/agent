"""A stand-in for GitHub behind the writer of the measuring runs (`agent_hub.measuring.writer`): one repository in
memory with its commits, files, branches and pull requests. It takes a write only when the operation
`measuring.results` may send it (`agent_hub.dfx_app.results`), and moves a branch only forward, as GitHub does without
force."""

from __future__ import annotations

import base64
import hashlib
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any

import psycopg

from agent_hub.dfx_app import results
from agent_hub.dfx_app.pending import Pending
from agent_hub.dfx_app.provider import DfxAppError
from agent_hub.measuring import writer
from agent_hub.notifications import signals as worker
from agent_hub.pulls import lists
from agent_hub.stream.bus import STREAM_CHANNEL, WAKE, decode
from agent_hub.stream.publish import Published

CORE = "invented-org/core"
TESTS, TIMES = lists.DEFAULT[lists.TESTS], lists.DEFAULT[lists.TIMES]
Files = dict[str, str]


@contextmanager
def prompted(context: Any) -> Iterator[None]:
    """The notification worker with the hub's context, as the running hub binds it; its work is done at the end."""
    worker.bind(context)
    try:
        yield
    finally:
        worker.wait()
        worker.bind(None)


class Heard:
    """What another hub process receives on the live bus: a connection of its own that listens to `hub_stream`."""

    def __init__(self, url: str) -> None:
        self.connection = psycopg.connect(url, autocommit=True)
        self._own = self.connection.info.backend_pid
        self._notices: list[psycopg.Notify] = []
        self._asked = 0
        self.connection.add_notify_handler(self._notices.append)
        self.connection.execute(f"LISTEN {STREAM_CHANNEL}")

    def items(self) -> list[Published]:
        """Every frame whose transaction is committed by now: PostgreSQL delivers in the order of the commits, so each
        of them is here before the empty message this connection sends itself."""
        self._asked += 1
        self.connection.execute("SELECT pg_notify(%s, %s)", (STREAM_CHANNEL, WAKE))
        until = time.monotonic() + 10
        while sum(notice.pid == self._own for notice in self._notices) < self._asked:
            assert time.monotonic() < until, "the own message did not come back"
            self.connection.execute("SELECT 1")
        return [decode(notice.payload).item for notice in self._notices if notice.payload != WAKE]


@contextmanager
def heard(url: str) -> Iterator[Heard]:
    listener = Heard(url)
    try:
        yield listener
    finally:
        listener.connection.close()


@dataclass(frozen=True)
class Commit:
    files: Files
    parents: tuple[str, ...] = ()
    message: str = ""


def _sha(*parts: object) -> str:
    return hashlib.sha1(repr(parts).encode(), usedforsecurity=False).hexdigest()


def _blob(text: str) -> str:
    """An ID that holds the content of a file; `\\udcff` in the text stands for a byte that is no UTF-8."""
    return base64.urlsafe_b64encode(text.encode(errors="surrogateescape")).decode()


def _named(pull: dict[str, Any]) -> dict[str, Any]:
    """A pull request as GitHub's list names it."""
    return {**pull, "head": {"ref": pull["head"], "repo": {"full_name": CORE}}, "base": {"ref": pull["base"]}}


@dataclass
class GitHub:
    """`refused` answers a step, `METHOD path`, with this status once; `verified` is what GitHub says of new commits."""

    files: Files
    verified: bool = True
    commits: dict[str, Commit] = field(default_factory=dict)
    trees: dict[str, Files] = field(default_factory=dict)
    refs: dict[str, str] = field(default_factory=dict)
    pulls: list[dict[str, Any]] = field(default_factory=list)
    refused: dict[str, int] = field(default_factory=dict)
    writes: list[str] = field(default_factory=list)
    asked: list[str] = field(default_factory=list)
    own: str | None = None
    text: str = ""
    seen: results.Seen = field(default_factory=lambda: results.Seen(CORE))
    org: str = ""
    pending: Pending = field(init=False)
    """The hub's record of open refreshes: what `keep` took, or that of a test's database."""

    def __post_init__(self) -> None:
        self.pending = lambda _org, _repo, commit, _number: commit == self.own
        self.develop(self.files)

    def develop(self, files: Files) -> str:
        """Develop moves on to these files."""
        head = self.refs.get("develop")
        self.refs["develop"] = self._commit(files, (head,) if head else (), "develop")
        return self.refs["develop"]

    def repository(self, org: str, name: str) -> writer.Repository:
        self.org = org
        self.seen = results.Seen(CORE)  # each has a client of its own
        return writer.Repository(self, name)

    def keep(self, commit: str, text: str) -> None:
        """What the hub keeps of a pass, for the tests without its database."""
        self.own, self.text = commit, text

    def record(self, commit: str, keep: Callable[[str], None]) -> None:
        assert self.seen.made(commit), commit
        keep(commit)

    def recover(self, commit: str, number: int) -> None:
        """As `provider.ScopedClient.recover`, with the record of the test (`pending`)."""
        self.seen.begins()
        recovery = results.Recovery(commit, number)
        self._check_pending(recovery)
        self.seen.recovers(recovery)

    def _check_pending(self, recovery: results.Recovery) -> None:
        if not self.pending(self.org, CORE, recovery.commit, recovery.number):
            raise DfxAppError("recovery_refused")

    def branch(self) -> Commit:
        return self.commits[self.refs[results.BRANCH]]

    def _tree(self, files: Files) -> str:
        sha = _sha("tree", sorted(files.items()))
        self.trees[sha] = files
        return sha

    def _commit(self, files: Files, parents: tuple[str, ...], message: str) -> str:
        self._tree(files)
        sha = _sha("commit", sorted(files.items()), parents, message)
        self.commits[sha] = Commit(files, parents, message)
        return sha

    def _follows(self, commit: str, earlier: str) -> bool:
        return commit == earlier or any(self._follows(one, earlier) for one in self.commits[commit].parents)

    def request(
        self, method: str, path: str, *, json: Any = None, params: Mapping[str, str | int] | None = None
    ) -> Any:
        rest = path.removeprefix(f"/repos/{CORE}/")
        step = f"{method} {rest}"
        recovery = None if method == "GET" else self.seen.taken()
        if recovery is not None:  # as `provider.ScopedClient.request`, before anything is sent
            assert recovery.fits(method, rest, json), (step, json)
            self._check_pending(recovery)
        self.asked.append(step)
        if step in self.refused:
            return SimpleNamespace(status=self.refused.pop(step), data={"message": "refused"})
        assert method == "GET" or recovery is not None or self.seen.allowed(method, rest, json), (step, json)
        answer = self._answer(method, rest, step, json, dict(params or {}))
        self.seen.took(method, rest, answer.status, answer.data)
        if recovery is not None:
            self.seen.recovers(recovery.after(answer.status, answer.data))
        return answer

    def _answer(self, method: str, rest: str, step: str, json: Any, params: dict[str, Any]) -> Any:
        if method == "GET":
            return self._read(rest, params)
        assert any(verb == method and pattern.fullmatch(rest) for verb, pattern in results.WRITES), step
        self.writes.append(step)
        return self._write(method, rest, json)

    def _read(self, rest: str, params: dict[str, Any]) -> Any:
        def found(data: Any) -> Any:
            return SimpleNamespace(status=200, data=data)

        if rest.startswith("git/ref/heads/"):
            head = self.refs.get(rest.removeprefix("git/ref/heads/"))
            return found({"object": {"sha": head}}) if head else SimpleNamespace(status=404, data={})
        if rest.startswith("git/commits/"):
            commit = rest.removeprefix("git/commits/")
            held = self.commits[commit]
            parents = [{"sha": sha} for sha in held.parents]
            return found({"tree": {"sha": self._tree(held.files)}, "parents": parents, "message": held.message})
        if rest.startswith("contents/"):
            place = rest.removeprefix("contents/") + "/"
            below: dict[str, dict[str, str]] = {}
            files = self.commits[params["ref"]].files
            for name, text in files.items():
                if name.startswith(place):
                    child, deeper, _ = name.removeprefix(place).partition("/")
                    held_below = sorted(one for one in files.items() if one[0].startswith(f"{place}{child}/"))
                    sha = _sha("tree", held_below) if deeper else _blob(text)
                    below[child] = {"path": place + child, "type": "dir" if deeper else "file", "sha": sha}
            file = place.removesuffix("/")
            if file in self.commits[params["ref"]].files:
                sha = _blob(self.commits[params["ref"]].files[file])
                return found({"path": file, "type": "file", "sha": sha})
            return found(list(below.values())) if below else SimpleNamespace(status=404, data={})
        if rest.startswith("git/blobs/"):
            content = base64.urlsafe_b64decode(rest.removeprefix("git/blobs/"))
            return found({"content": base64.encodebytes(content).decode()})
        assert (rest, params["head"], params["base"]) == ("pulls", f"invented-org:{results.BRANCH}", results.BASE)
        return found([_named(pull) for pull in self.pulls if pull["state"] == params["state"]])

    def _write(self, method: str, rest: str, body: dict[str, Any]) -> Any:
        def made(data: Any) -> Any:
            return SimpleNamespace(status=201 if method == "POST" else 200, data=data)

        if rest == "git/trees":
            files = {**self.commits[body["base_tree"]].files, **{one["path"]: one["content"] for one in body["tree"]}}
            return made({"sha": self._tree(files)})
        if rest == "git/commits":
            sha = self._commit(self.trees[body["tree"]], tuple(body["parents"]), body["message"])
            return made({"sha": sha, "verification": {"verified": self.verified}})
        if rest.startswith("git/refs"):
            held = self.refs.get(results.BRANCH)
            if (held is None) != (method == "POST") or (held is not None and not self._follows(body["sha"], held)):
                return SimpleNamespace(status=422, data={})
            self.refs[results.BRANCH] = body["sha"]
            return made({"object": {"sha": body["sha"]}})
        if method == "POST":
            self.pulls.append({"number": len(self.pulls) + 7, "state": "open", **body})
            return made(self.pulls[-1])
        [pull] = [one for one in self.pulls if one["number"] == int(rest.removeprefix("pulls/"))]
        pull.update(body)
        return made(pull)
