"""The counted requests of the hub's read of a repository's `CONTRIBUTING.md` (`agent_hub.automerge.rules.text_read.
contributing`, ahead of package S6 of ADR-2032, which later replaces this read by the mirror): through the hub's real
App client (`GitHubApp.rest` with its ETag cache, `hubfacts.AppRead`) against a GitHub that answers conditional
requests as GitHub does - a `304` for an unchanged answer, which counts against no budget, and a `404` for a missing
path, which counts. Before, every `build_due` call began with the counted `404` of `.github/CONTRIBUTING.md`; now the
listing of `.github`, mostly a `304`, decides whether that path is asked. The rule's text is the same in every case
(`before` reads with today's probe of every path, `_named` always true)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from agent_hub.automerge import hubfacts
from agent_hub.automerge.rules import text_read
from agent_hub.pulls.github_app import AppCredentials, GitHubApp
from tests.platform.hub.pulls.test_github_app import NOW, TOKEN_PATH, Clock, token_answer

CONTENTS = "/repos/o/r/contents/"


@pytest.fixture(scope="module")
def key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@dataclass
class Repo:
    """The files of the base branch at its current tip; GitHub's answers to the contents API with an ETag of their
    body, `304` to a request that names it, `404` for a missing path. `sent` records every answer's path and status."""

    files: dict[str, str]
    sent: list[tuple[str, int]] = field(default_factory=list)

    def _body(self, path: str) -> Any:
        if path in self.files:
            return {
                "type": "file",
                "encoding": "base64",
                "content": base64.b64encode(self.files[path].encode()).decode(),
            }
        prefix = f"{path}/"
        names = sorted({name[len(prefix) :].split("/")[0] for name in self.files if name.startswith(prefix)})
        if not names:
            return None
        return [
            {
                "name": name,
                "type": "file" if f"{prefix}{name}" in self.files else "dir",
                "path": f"{prefix}{name}",
                "sha": self._sha(f"{prefix}{name}"),  # as GitHub's: the entry's blob or tree, so it follows its content
            }
            for name in names
        ]

    def _sha(self, path: str) -> str:
        below = sorted((name, text) for name, text in self.files.items() if name == path or name.startswith(f"{path}/"))
        return hashlib.sha1(json.dumps(below).encode(), usedforsecurity=False).hexdigest()

    async def handle(self, request: httpx.Request) -> httpx.Response:
        if request.url.path == TOKEN_PATH:
            return token_answer()
        assert request.url.params.get("ref") == "develop"
        path = request.url.path.removeprefix(CONTENTS)
        headers = {"x-ratelimit-remaining": "4000", "x-ratelimit-reset": str(int(NOW) + 3600)}
        body = self._body(path)
        if body is None:
            self.sent.append((path, 404))
            return httpx.Response(404, json={"message": "Not Found"}, headers=headers)
        etag = '"' + hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16] + '"'
        if request.headers.get("if-none-match") == etag:
            self.sent.append((path, 304))
            return httpx.Response(304, headers={**headers, "etag": etag})
        self.sent.append((path, 200))
        return httpx.Response(200, json=body, headers={**headers, "etag": etag})

    def counted(self, start: int = 0) -> list[tuple[str, int]]:
        """The answers since `start` that count against the budget: everything but a `304`."""
        return [answer for answer in self.sent[start:] if answer[1] != 304]


PASS_AT = datetime(2027, 1, 15, 8, 0, tzinfo=UTC)
"""The reader's clock of a pass (`hubfacts.AppRead` keeps an answer for `MEMO_S` of it)."""


class Reader:
    """The hub's App client over `repo`, reading the rule as now or as before (every path probed). Each `rule` is the
    build of a `build_due` call of its own, so it reads through a new `hubfacts.AppRead`, as every `build_due` call
    makes one (the urgent builds and the other builds of a reader pass each have their own); `builds` reads several
    builds of one `build_due` call through one `AppRead`."""

    def __init__(self, key: rsa.RSAPrivateKey, repo: Repo, *, before: bool, monkeypatch: pytest.MonkeyPatch) -> None:
        credentials = AppCredentials(app_id=42, installation_id=77, key=key)
        self.app = GitHubApp(
            credentials, transport=httpx.MockTransport(repo.handle), clock=Clock(), api_url="https://api.github.test"
        )
        self.repo = repo
        self.before = before
        self.monkeypatch = monkeypatch

    def rule(self) -> tuple[tuple[str, str] | None, list[tuple[str, int]]]:
        """The text and path found by the build of a new `build_due` call, and the answers this read got."""
        found, sent = self.builds(1)
        return found[0], sent

    def builds(self, count: int) -> tuple[list[tuple[str, str] | None], list[tuple[str, int]]]:
        """The text and path found by `count` builds of one `build_due` call, and the answers they got together."""
        start = len(self.repo.sent)
        read = hubfacts.AppRead(self.app, lambda: PASS_AT)

        async def run() -> list[tuple[str, str] | None]:
            return [await text_read.contributing(read, "o/r", "develop") for _ in range(count)]

        with self.monkeypatch.context() as patch:
            if self.before:
                patch.setattr(text_read, "_named", always)
            found = asyncio.run(run())
        return found, self.repo.sent[start:]


async def always(*_: Any) -> bool:
    return True


def pair(key: rsa.RSAPrivateKey, files: dict[str, str], monkeypatch: pytest.MonkeyPatch) -> tuple[Reader, Reader]:
    """A reader as now and one as before, each over its own copy of the same repository."""
    now = Reader(key, Repo(dict(files)), before=False, monkeypatch=monkeypatch)
    before = Reader(key, Repo(dict(files)), before=True, monkeypatch=monkeypatch)
    return now, before


def change(*readers: Reader, edit: Callable[[dict[str, str]], None]) -> None:
    """A new tip of the base branch: the same change in every reader's repository."""
    for reader in readers:
        edit(reader.repo.files)


ROOT = "CONTRIBUTING.md"
HIDDEN = ".github/CONTRIBUTING.md"
WORKFLOW = ".github/workflows/ci.yml"


def test_a_root_file_costs_one_counted_request_once_and_none_while_the_tip_stands(
    key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    now, before = pair(key, {ROOT: "Rule one.", WORKFLOW: "on: push"}, monkeypatch)
    # first read: before the counted 404 of `.github/CONTRIBUTING.md` and the root file; now the listing and the file
    found, sent = now.rule()
    assert found == ("Rule one.", ROOT)
    assert sent == [(".github", 200), (ROOT, 200)]
    old, old_sent = before.rule()
    assert old == found
    assert old_sent == [(HIDDEN, 404), (ROOT, 200)]
    # the next `build_due` calls on the same tip: now nothing counted (two 304s); before one counted 404 in each call
    for _ in range(3):
        found, sent = now.rule()
        assert (found, sent) == (("Rule one.", ROOT), [(".github", 304), (ROOT, 304)])
        old, old_sent = before.rule()
        assert (old, old_sent) == (found, [(HIDDEN, 404), (ROOT, 304)])
    assert len(now.repo.counted()) == 2
    assert len(before.repo.counted()) == 5


def test_a_new_tip_reads_again_and_a_file_added_under_github_wins_at_once(
    key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    now, before = pair(key, {ROOT: "Rule one.", WORKFLOW: "on: push"}, monkeypatch)
    now.rule()
    before.rule()
    # a new tip that changes the root file: the listing stands (304), the file is read again
    change(now, before, edit=lambda files: files.update({ROOT: "Rule two."}))
    found, sent = now.rule()
    assert (found, sent) == (("Rule two.", ROOT), [(".github", 304), (ROOT, 200)])
    assert before.rule() == (found, [(HIDDEN, 404), (ROOT, 200)])
    # a new tip that changes a workflow: the listing's entry `workflows` names another tree, so the listing is read
    # once more (counted), the root file stands; before, the same tip cost its 404
    change(now, before, edit=lambda files: files.update({WORKFLOW: "on: pull_request"}))
    assert now.rule() == (("Rule two.", ROOT), [(".github", 200), (ROOT, 304)])
    assert before.rule() == (("Rule two.", ROOT), [(HIDDEN, 404), (ROOT, 304)])
    # a file added under `.github` changes the listing: the next read finds it and it wins, as before
    change(now, before, edit=lambda files: files.update({HIDDEN: "Hidden rule."}))
    found, sent = now.rule()
    assert (found, sent) == (("Hidden rule.", HIDDEN), [(".github", 200), (HIDDEN, 200)])
    assert before.rule() == (found, [(HIDDEN, 200)])
    # and while it stands, every read is a 304
    assert now.rule() == (found, [(".github", 304), (HIDDEN, 304)])
    # removed again: the listing changes and the root file is the rule once more
    change(now, before, edit=lambda files: files.__delitem__(HIDDEN))
    found, sent = now.rule()
    assert (found, sent) == (("Rule two.", ROOT), [(".github", 200), (ROOT, 304)])
    assert before.rule()[0] == found


def test_a_repository_without_github_keeps_its_one_404(key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch) -> None:
    now, before = pair(key, {"docs/CONTRIBUTING.md": "Docs rule."}, monkeypatch)
    for _ in range(2):
        found, sent = now.rule()
        old, old_sent = before.rule()
        assert found == old == ("Docs rule.", "docs/CONTRIBUTING.md")
        assert [answer for answer in sent if answer[1] == 404] == [(".github", 404), (ROOT, 404)]
        assert [answer for answer in old_sent if answer[1] == 404] == [(HIDDEN, 404), (ROOT, 404)]
    # no file at all: the same counted 404s as before, and no rule
    now, before = pair(key, {"src/app.py": "x = 1"}, monkeypatch)
    assert now.rule() == (None, [(".github", 404), (ROOT, 404), ("docs/CONTRIBUTING.md", 404)])
    assert before.rule() == (None, [(HIDDEN, 404), (ROOT, 404), ("docs/CONTRIBUTING.md", 404)])


def test_the_builds_of_one_build_due_call_ask_once_before_and_now(
    key: rsa.RSAPrivateKey, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`hubfacts.AppRead` keeps every answer of its `build_due` call for `MEMO_S`, a `404` too (#2076): the five builds
    of one call cost the counted `404` of `.github/CONTRIBUTING.md` once before, and now the listing once instead. So
    the saving is one counted `404` per `build_due` call with a build of the base (the urgent builds and the other
    builds of a reader pass each read through their own `AppRead`), and again after `MEMO_S`, not per build."""
    now, before = pair(key, {ROOT: "Rule one.", WORKFLOW: "on: push"}, monkeypatch)
    now.rule()
    before.rule()
    found, sent = now.builds(5)
    assert found == [("Rule one.", ROOT)] * 5
    assert sent == [(".github", 304), (ROOT, 304)]
    old, old_sent = before.builds(5)
    assert old == found
    assert old_sent == [(HIDDEN, 404), (ROOT, 304)]
