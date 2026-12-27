"""U-RUN-github (ADR-2032 S10, `agent_runner.github.absent`): a file a repository does not have costs a counted request
once, then nothing while the listing of its directory stays the same; a file that appears, a listing that may be cut and
a ref that does not exist are asked for as before. Requests counted against a transport that answers `304`."""

from __future__ import annotations

import asyncio
import time
from typing import Any

import httpx
import pytest

from agent_runner.github import absent, quota
from agent_runner.github.client import GitHubClient, GitHubError, RateGate

from .run10_kit import rest_only

REPO = "octo-org/hello"
ROOT = f"/repos/{REPO}/contents"


class Contents:
    """GitHub's contents API over `files` (path -> text) at every ref but `gone`; `counted` lists what the quota pays:
    every answer but a `304`."""

    def __init__(self, *files: str) -> None:
        self.files = set(files)
        self.counted: list[str] = []
        self.failing: set[str] = set()
        self.odd: dict[str, Any] = {}

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(ROOT).strip("/")
        ref = request.url.params.get("ref")
        found = None if ref == "gone" else self.odd.get(path, self.answer(path))
        etag = f'"{hash(repr(found))}"'
        if found is not None and request.headers.get("If-None-Match") == etag:
            return httpx.Response(304, headers={"ETag": etag})
        self.counted.append(path)
        if path in self.failing:
            return httpx.Response(500, json={"message": "boom"})
        if found is None:
            return httpx.Response(404, json={"message": "Not Found"})
        return httpx.Response(200, json=found, headers={"ETag": etag})

    def answer(self, path: str) -> Any:
        if path in self.files:
            return {"type": "file", "name": path.rpartition("/")[2]}
        start = f"{path}/" if path else ""
        names = sorted({name.removeprefix(start).split("/")[0] for name in self.files if name.startswith(start)})
        return [{"name": name} for name in names] or None


def read(github: Contents, cache: quota.ResponseCache, path: str, ref: str | None = "develop", key: str = "k") -> Any:
    async def main() -> Any:
        async with GitHubClient(
            api_url="https://api.example",
            web_url="https://github.example",
            token="token",
            wall=time.time,
            sleep=asyncio.sleep,
            gate=RateGate(),
            transport=rest_only(github),
            cache=cache,
            cache_key=key,
        ) as client:
            answer = await absent.contents(client, REPO, path, ref)
            return None if answer is None else answer.data

    return asyncio.run(main())


def test_a_missing_file_is_counted_once_and_free_while_its_directory_stays() -> None:
    github, cache = Contents(".agent/ci.json", "README.md"), quota.ResponseCache()
    path = ".agent/migrations.json"
    assert read(github, cache, path) is None
    assert read(github, cache, path) is None
    assert github.counted == [path, ".agent"]
    for _ in range(5):
        assert read(github, cache, path) is None
    assert github.counted == [path, ".agent"]
    # it appears: the listing names it, and it is read
    github.files.add(path)
    assert read(github, cache, path)["name"] == "migrations.json"
    assert github.counted == [path, ".agent", ".agent", path]
    assert not cache.absent
    read(github, cache, path)
    assert len(github.counted) == 4


def test_a_missing_directory_is_looked_up_in_the_root() -> None:
    github, cache = Contents("README.md"), quota.ResponseCache()
    for _ in range(6):
        assert read(github, cache, ".github/agent-approval.json", None) is None
    assert github.counted == [".github/agent-approval.json", ".github", ""]


def test_what_one_identity_did_not_find_says_nothing_for_another() -> None:
    github, cache = Contents("README.md"), quota.ResponseCache()
    assert read(github, cache, "a.txt") is None
    assert read(github, cache, "a.txt", key="other") is None
    assert github.counted == ["a.txt", "a.txt"]


def test_a_listing_that_proves_nothing_asks_for_the_file(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(absent, "LISTING_MAX", 2)
    for listing in ([{"name": "a"}, {"name": "b"}], [{"no": "name"}], ["text"], {"name": "a file"}):
        github, cache = Contents("dir/a"), quota.ResponseCache()
        github.odd["dir"] = listing
        for _ in range(3):
            assert read(github, cache, "dir/c") is None
        assert github.counted.count("dir/c") == 3, listing


def test_a_ref_that_does_not_exist_and_a_failure_are_asked_as_before() -> None:
    github, cache = Contents("README.md"), quota.ResponseCache()
    for _ in range(3):
        assert read(github, cache, "a.txt", "gone") is None
    assert github.counted.count("a.txt") == 3
    github.failing.add("a.txt")
    with pytest.raises(GitHubError) as failed:
        read(github, cache, "a.txt")
    assert failed.value.kind == "server_error"


def test_the_memory_is_bounded_and_cleared(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(quota, "ABSENT_KEPT", 2)
    cache = quota.ResponseCache()
    for path in ("a", "b", "c"):
        cache.saw_absent(("k", REPO, path, None))
    assert [key[2] for key in cache.absent] == ["b", "c"]
    cache.clear()
    assert not cache.was_absent(("k", REPO, "c", None))
