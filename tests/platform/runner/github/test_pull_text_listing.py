"""The counted requests of the device's read of a repository's `CONTRIBUTING.md` (`pull_text.contributing`): through
the device's real `GitHubClient` with its ETag cache (`quota.ResponseCache`) against a GitHub that answers conditional
requests as GitHub does - a `304` for an unchanged answer, which counts against no budget, and a `404` for a missing
path, which counts and is never kept. Before, every rule read (the watch's `_rule_of`, the text gate's pre-checks, the
merge's `facts_of`) began with the counted `404` of `.github/CONTRIBUTING.md` in a repository that keeps the file at
the root; now the listing of `.github`, mostly a `304`, decides whether that path is asked (`pull_text._named`, as the
hub's `text_read._named`). The rule's text and path are the same in every case (`before` reads with every path probed,
`_named` always true).

GitHub is `httpx.MockTransport`; no request leaves the test."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx
import pytest

from agent_runner.github import absent, pull_text, quota, text_gate, text_rules
from agent_runner.github.client import GitHubClient, GitHubError, RateGate

from .run10_kit import rest_only

NOW = 1_800_000_000.0
CONTENTS = "/repos/o/r/contents/"
ROOT = "CONTRIBUTING.md"
HIDDEN = ".github/CONTRIBUTING.md"
DOCS = "docs/CONTRIBUTING.md"
WORKFLOW = ".github/workflows/ci.yml"
Sent = list[tuple[str, int]]
Found = tuple[str, str] | None


@dataclass
class Repo:
    """The files of the base branch at its current tip; GitHub's answers to the contents API with an ETag of their
    body, `304` to a request that names it, `404` for a missing path. `sent` records every answer's path and status;
    `override` answers a path otherwise (a status, or a body)."""

    files: dict[str, str]
    sent: Sent = field(default_factory=list)
    override: dict[str, Any] = field(default_factory=dict)

    def _body(self, path: str) -> Any:
        if path in self.override:
            return self.override[path]
        if path in self.files:
            encoded = base64.b64encode(self.files[path].encode()).decode()
            return {"type": "file", "encoding": "base64", "content": encoded}
        prefix = f"{path}/" if path else ""
        names = sorted({name[len(prefix) :].split("/")[0] for name in self.files if name.startswith(prefix)})
        if not names:
            return None
        # as GitHub's: each entry's `sha` names its blob or tree, so the listing follows every change below `.github`
        return [
            {"name": name, "type": "file" if prefix + name in self.files else "dir", "sha": self._sha(prefix + name)}
            for name in names
        ]

    def _sha(self, path: str) -> str:
        below = sorted((name, text) for name, text in self.files.items() if name == path or name.startswith(f"{path}/"))
        return hashlib.sha1(json.dumps(below).encode(), usedforsecurity=False).hexdigest()

    def handle(self, request: httpx.Request) -> httpx.Response:
        assert request.url.params.get("ref") == "develop"
        path = f"{request.url.path}/".removeprefix(CONTENTS).rstrip("/")
        body = self._body(path)
        if isinstance(body, int):
            self.sent.append((path, body))
            return httpx.Response(body, json={"message": "failed"})
        if body is None:
            self.sent.append((path, 404))
            return httpx.Response(404, json={"message": "Not Found"})
        etag = '"' + hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()[:16] + '"'
        if request.headers.get("if-none-match") == etag:
            self.sent.append((path, 304))
            return httpx.Response(304, headers={"etag": etag})
        self.sent.append((path, 200))
        return httpx.Response(200, json=body, headers={"etag": etag})


def client_of(repo: Repo, token: str = "double-token") -> GitHubClient:  # not a secret: the mock answers any token
    async def sleep(_seconds: float) -> None:
        return None

    return GitHubClient(
        api_url="https://api.example",
        web_url="https://example",
        token=token,
        wall=lambda: NOW,
        sleep=sleep,
        gate=RateGate(),
        transport=rest_only(repo.handle),
        cache=quota.ResponseCache(),
    )


async def always(*_: Any) -> bool:
    return True


async def plain(client: GitHubClient, repo: str, path: str, ref: str | None) -> Any:
    """The read of a path as it was before a missing one was remembered (`absent.contents`)."""
    try:
        return await client.request("GET", f"/repos/{repo}/contents/{path}", params={"ref": str(ref)})
    except GitHubError as error:
        if error.kind != "not_found":
            raise
        return None


def reads(
    files: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    *,
    before: bool,
    count: int = 1,
    between: Callable[[Repo, int], None] | None = None,
    override: dict[str, Any] | None = None,
) -> list[tuple[Found, Sent]]:
    """`count` rule reads of one client (one device, one identity) over its own repository, as now or as before;
    `between(repo, n)` changes the repository before read `n`. Each read's text and path and the answers it got."""
    repo = Repo(dict(files), override=dict(override or {}))
    found: list[tuple[Found, Sent]] = []

    async def run() -> None:
        async with client_of(repo) as client:
            for n in range(count):
                if between is not None:
                    between(repo, n)
                start = len(repo.sent)
                found.append((await pull_text.contributing(client, "o/r", "develop"), repo.sent[start:]))

    with monkeypatch.context() as patch:
        if before:
            patch.setattr(pull_text, "_named", always)
            patch.setattr(absent, "contents", plain)
        asyncio.run(run())
    return found


def answers(found: list[tuple[Found, Sent]]) -> list[Found]:
    return [text for text, _ in found]


def counted_404(found: list[tuple[Found, Sent]]) -> int:
    return sum(1 for _, sent in found for _, status in sent if status == 404)


def test_a_root_file_sends_no_404_after_the_first_listing(monkeypatch: pytest.MonkeyPatch) -> None:
    """The measured case: the file at the root, `.github` holding workflows. Before, every read cost the counted `404`
    of `.github/CONTRIBUTING.md`; now the first read costs the listing's `200` and every further read two `304`s."""
    files = {ROOT: "Rule one.", WORKFLOW: "on: push"}
    now = reads(files, monkeypatch, before=False, count=4)
    old = reads(files, monkeypatch, before=True, count=4)
    assert answers(now) == answers(old) == [("Rule one.", ROOT)] * 4
    assert now[0][1] == [(".github", 200), (ROOT, 200)]
    assert [sent for _, sent in now[1:]] == [[(".github", 304), (ROOT, 304)]] * 3
    assert old[0][1] == [(HIDDEN, 404), (ROOT, 200)]
    assert [sent for _, sent in old[1:]] == [[(HIDDEN, 404), (ROOT, 304)]] * 3
    assert (counted_404(now), counted_404(old)) == (0, 4)
    counted = [status for _, sent in now for _, status in sent if status != 304]
    assert counted == [200, 200]  # the whole cost of four reads: the first listing and the first file


def test_a_second_token_keeps_its_own_listing(monkeypatch: pytest.MonkeyPatch) -> None:
    """A personal token keeps its answers under its own digest (`quota.token_key`): another token reads its listing
    once itself, then `304`s; no `404` either way."""
    repo = Repo({ROOT: "Rule one.", WORKFLOW: "on: push"})

    async def run() -> list[Found]:
        found: list[Found] = []
        for token in ("token-a", "token-b"):
            async with client_of(repo, token) as client:
                for _ in range(2):
                    found.append(await pull_text.contributing(client, "o/r", "develop"))
        return found

    assert asyncio.run(run()) == [("Rule one.", ROOT)] * 4
    assert repo.sent == [(".github", 200), (ROOT, 200), (".github", 304), (ROOT, 304)] * 2


@pytest.mark.parametrize(
    ("files", "expected"),
    [
        ({HIDDEN: "Hidden rule.", WORKFLOW: "on: push"}, ("Hidden rule.", HIDDEN)),
        ({HIDDEN: "Hidden rule.", ROOT: "Root rule."}, ("Hidden rule.", HIDDEN)),  # both: `.github/` wins, as before
        ({ROOT: "Root rule."}, ("Root rule.", ROOT)),  # no `.github` at all
        ({DOCS: "Docs rule.", WORKFLOW: "on: push"}, ("Docs rule.", DOCS)),
        ({WORKFLOW: "on: push"}, None),  # in neither place
        ({"src/app.py": "x = 1"}, None),
        ({".github": "a file, not a directory", ROOT: "Root rule."}, ("Root rule.", ROOT)),
        ({".github/contributing.md": "Other case.", ROOT: "Root rule."}, ("Root rule.", ROOT)),  # GitHub's case
    ],
)
def test_every_place_ends_in_the_same_rule_as_before(
    files: dict[str, str], expected: Found, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Each place the file may be (or not be) gives the same text and path as before, on the first read and again, and
    never more counted `404`s than before: a repository without `.github` trades the file's `404` for the listing's."""
    now = reads(files, monkeypatch, before=False, count=2)
    old = reads(files, monkeypatch, before=True, count=2)
    assert answers(now) == answers(old) == [expected, expected]
    assert counted_404(now) <= counted_404(old)


def test_a_change_under_github_is_seen_at_the_next_read(monkeypatch: pytest.MonkeyPatch) -> None:
    """A file added under `.github` changes the listing: the next read finds it and it wins; removed again, the root
    file binds once more - as before at every step."""

    def edit(repo: Repo, n: int) -> None:
        if n == 1:
            repo.files[HIDDEN] = "Hidden rule."
        if n == 3:
            del repo.files[HIDDEN]

    files = {ROOT: "Root rule.", WORKFLOW: "on: push"}
    now = reads(files, monkeypatch, before=False, count=4, between=edit)
    old = reads(files, monkeypatch, before=True, count=4, between=edit)
    expected = [("Root rule.", ROOT), ("Hidden rule.", HIDDEN), ("Hidden rule.", HIDDEN), ("Root rule.", ROOT)]
    assert answers(now) == answers(old) == expected
    assert now[1][1] == [(".github", 200), (HIDDEN, 200)]
    assert now[2][1] == [(".github", 304), (HIDDEN, 304)]
    assert now[3][1] == [(".github", 200), (ROOT, 304)]


@pytest.mark.parametrize(
    "listing",
    [
        502,  # a listing that fails otherwise
        {"type": "file", "name": ".github"},  # no listing
        [{"name": f"f{index}", "type": "file"} for index in range(pull_text.LISTING_MAX)],  # may be cut
        ["CONTRIBUTING.md"],  # an entry that is no object
        [{"name": 5, "type": "file"}],  # a name that is no string
        [{"type": "file"}],  # an entry without a name
    ],
)
@pytest.mark.parametrize("files", [{HIDDEN: "Hidden rule.", ROOT: "Root rule."}, {ROOT: "Root rule."}])
def test_a_listing_that_does_not_tell_asks_the_file_as_before(
    listing: Any, files: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """The fallback: a listing that does not tell whether `.github/CONTRIBUTING.md` exists asks that path, as before,
    so a file there still binds."""
    now = reads(files, monkeypatch, before=False, override={".github": listing})
    old = reads(files, monkeypatch, before=True, override={".github": listing})
    assert answers(now) == answers(old)
    assert [path for path, _ in now[0][1]][:2] == [".github", HIDDEN]


RULE_TEXT = (
    "Visible summary: at most four sentences of English, then at most four sentences of German, labeled `EN:` / `DE:`"
    " on their own lines.\n"
    "Required sections: `Production impact` and `Depends on`, visible after the summary in every pull request that is"
    " not Markdown-only, each once and at most six sentences or lines.\n"
)
"""A rule that requires the sections, as this repository's `CONTRIBUTING.md` states it."""


def test_a_rate_limited_listing_leaves_the_note_so_a_broken_text_keeps_its_own_refusal() -> None:
    """Second review of #2276: GitHub refuses the listing with `429` and `Retry-After`, which notes the wait for the
    running step; the path's read replaces the listing (`_named` names the file), so `_named` leaves the step's note as
    it was (`client.note_kept`, as `graphql_try`). The pipeline's `_noted_check` then neither holds the operation nor
    rewrites the pre-check's refusal to the quota's message (it does both only while `note.seconds` is set): a text that
    breaks the rule is refused `params_invalid` with the text rule's own message."""
    repo = Repo({HIDDEN: RULE_TEXT, WORKFLOW: "on: push"})

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == f"{CONTENTS}.github":
            repo.sent.append((".github", 429))
            return httpx.Response(429, json={"message": "slow down"}, headers={"retry-after": "30"})
        return repo.handle(request)

    async def sleep(_seconds: float) -> None:
        return None

    async def run() -> tuple[quota.Note, text_rules.Rule]:
        note = quota.Note()
        token = quota.NOTE.set(note)
        try:
            transport = rest_only(handle)
            client = GitHubClient(
                api_url="https://api.example",
                web_url="https://example",
                token="double-token",  # not a secret: the mock answers any token
                wall=lambda: NOW,
                sleep=sleep,
                gate=RateGate(),
                transport=transport,
                cache=quota.ResponseCache(),
            )
            async with client:
                rule = await pull_text.rule_at(client, "o/r", "develop")
        finally:
            quota.NOTE.reset(token)
        return note, rule

    note, rule = asyncio.run(run())
    assert repo.sent == [(".github", 429), (HIDDEN, 200)]
    assert (note.seconds, note.transient) == (None, False)  # nothing for the pipeline to hold or rewrite
    broken = text_rules.required("EN:\nOne sentence.\n", rule, markdown_only=False)
    assert broken
    assert text_gate.refused(broken).error()["code"] == "params_invalid"


def test_a_whole_listing_without_the_name_skips_the_path(monkeypatch: pytest.MonkeyPatch) -> None:
    """One entry below GitHub's limit is a whole listing: without `CONTRIBUTING.md` among it the path is not asked."""
    listing = [{"name": f"f{index}", "type": "file"} for index in range(pull_text.LISTING_MAX - 1)]
    now = reads({ROOT: "Root rule."}, monkeypatch, before=False, override={".github": listing})
    assert now == [(("Root rule.", ROOT), [(".github", 200), (ROOT, 200)])]
