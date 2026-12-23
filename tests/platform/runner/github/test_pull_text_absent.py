"""A missing `CONTRIBUTING.md` path is not asked again while its `404` is kept (`pull_text.contributing`, module
docstring "A missing path", 2026-12-23).

GitHub is `httpx.MockTransport`; no request leaves the test.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
from typing import Any

import httpx

from agent_runner.github import pull_text, quota, watch
from agent_runner.github.client import GitHubClient, GitHubError, RateGate

NOW = 1_800_000_000.0
ETAG = '"contributing"'
TEXT = "# Contributing\n"
PROBE = "/repos/o/r/contents/.github/CONTRIBUTING.md"
LISTING = "/repos/o/r/contents/.github"
"""The listing `pull_text._named` reads before `PROBE`: the probe of `.github/CONTRIBUTING.md` starts with it."""
ROOT = "/repos/o/r/contents/CONTRIBUTING.md"
LISTED = '"listing"'


class GitHub:
    """GitHub with the file at `path`: every request it saw (path, ref), a `304` for the file's `ETag`; a `.github`
    directory (its listing naming the file) only when `path` is below it."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.seen: list[tuple[str, str | None]] = []

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.seen.append((request.url.path, request.url.params.get("ref")))
        if request.url.path == LISTING and self.path.startswith(".github/"):
            if request.headers.get("If-None-Match") == LISTED:
                return httpx.Response(304, headers={"ETag": LISTED})
            return httpx.Response(200, json=[{"name": "CONTRIBUTING.md", "type": "file"}], headers={"ETag": LISTED})
        if request.url.path != f"/repos/o/r/contents/{self.path}":
            return httpx.Response(404, json={"message": "Not Found"})
        if request.headers.get("If-None-Match") == ETAG:
            return httpx.Response(304, headers={"ETag": ETAG})
        content = base64.b64encode(TEXT.encode()).decode()
        return httpx.Response(200, json={"content": content}, headers={"ETag": ETAG})

    def asked(self, path: str) -> int:
        return sum(1 for seen, _ in self.seen if seen == path)


def client_of(github: GitHub, clock: list[float], *, fresh: bool = True) -> GitHubClient:
    async def sleep(_seconds: float) -> None:
        return None

    return GitHubClient(
        api_url="https://api.example",
        web_url="https://example",
        token="double-token",  # not a secret: the mock answers every token alike
        wall=lambda: clock[0],
        sleep=sleep,
        gate=RateGate(),
        transport=httpx.MockTransport(github.answer),
        cache=quota.ResponseCache(),
        meter=quota.Meter(),
        fresh=fresh,
    )


def read(client: GitHubClient, kind: str = "keeper", ref: str | None = "develop") -> tuple[str, str] | None:
    async def run() -> tuple[str, str] | None:
        token = quota.CALLER.set((kind, None))
        try:
            return await pull_text.contributing(client, "o/r", ref)
        finally:
            quota.CALLER.reset(token)

    return asyncio.run(run())


def test_the_second_read_sends_no_probe_of_the_missing_path() -> None:
    github, clock = GitHub("CONTRIBUTING.md"), [NOW]
    client = client_of(github, clock)
    assert read(client) == (TEXT, "CONTRIBUTING.md")
    assert read(client, "github.update_pull_request") == (TEXT, "CONTRIBUTING.md")
    assert github.asked(LISTING) == 1
    assert github.asked(PROBE) == 0  # no `.github`: the listing's `404` proves the path missing
    assert github.asked(ROOT) == 2  # the file keeps its `ETag`: the second read is a `304`
    calls = client.meter.calls
    assert calls[("github.update_pull_request", "GET /repos/{r}/*/*/*", "fresh")] == 1
    assert calls[("github.update_pull_request", "GET /repos/{r}/*/*", "not_modified")] == 1


def test_github_merge_always_probes_and_its_answer_ends_a_mark_the_file_proves_wrong() -> None:
    github, clock = GitHub("CONTRIBUTING.md"), [NOW]
    client = client_of(github, clock)
    read(client)
    read(client, "github.merge")
    read(client, "github.merge")
    assert github.asked(LISTING) == 3
    github.path = ".github/CONTRIBUTING.md"  # added on the base
    assert read(client, "github.merge") == (TEXT, ".github/CONTRIBUTING.md")
    assert read(client) == (TEXT, ".github/CONTRIBUTING.md")  # the merge's answer ended the mark at once
    assert github.asked(LISTING) == 5
    assert github.asked(PROBE) == 2


def test_the_window_ends_the_kept_404() -> None:
    github, clock = GitHub("CONTRIBUTING.md"), [NOW]
    client = client_of(github, clock)
    read(client)
    github.path = ".github/CONTRIBUTING.md"  # added on the base: seen at most one window late
    clock[0] = NOW + quota.FRESH_REPO_S - 1
    assert read(client) is None  # the kept `404` holds, and the root has no file any more
    assert github.asked(LISTING) == 1
    clock[0] = NOW + quota.FRESH_REPO_S
    assert read(client) == (TEXT, ".github/CONTRIBUTING.md")
    assert github.asked(LISTING) == 2


def test_a_file_under_github_is_read_as_before() -> None:
    github, clock = GitHub(".github/CONTRIBUTING.md"), [NOW]
    client = client_of(github, clock)
    for _ in range(3):
        assert read(client) == (TEXT, ".github/CONTRIBUTING.md")
    assert github.asked(PROBE) == 3  # one `200`, then `304`s
    assert github.asked(ROOT) == 0
    assert client.meter.calls[("keeper", "GET /repos/{r}/*/*/*", "not_modified")] == 2


def test_a_repository_without_the_file_keeps_each_missing_path() -> None:
    github, clock = GitHub("nowhere.md"), [NOW]
    client = client_of(github, clock)
    assert read(client) is None
    assert read(client) is None
    assert len(github.seen) == 3


def test_another_ref_and_a_client_of_its_own_ask_again() -> None:
    github, clock = GitHub("CONTRIBUTING.md"), [NOW]
    client = client_of(github, clock)
    read(client)
    read(client, ref="main")
    read(client, ref=None)
    assert [ref for path, ref in github.seen if path == LISTING] == ["develop", "main", None]
    alone = client_of(github, clock, fresh=False)
    read(alone)
    read(alone)
    assert github.asked(LISTING) == 5


def test_the_watch_reads_a_file_added_at_a_new_tip_at_once_despite_a_kept_404() -> None:
    """Review 1 of #2245: the watch reads the rule once per base tip (`watch._rule_of`), so a kept `404` would keep the
    wrong rule for that tip until the base moves again; it asks every path instead and keeps what it finds."""
    github, clock = GitHub("CONTRIBUTING.md"), [NOW]
    client = client_of(github, clock)
    kept = watch.Memory()

    async def rule_at(tip: str) -> tuple[Any, str]:
        token = quota.CALLER.set(("keeper", None))
        try:
            return await watch._rule_of(kept, client, "o/r", "develop", tip)
        finally:
            quota.CALLER.reset(token)

    def digest(path: str) -> str:
        return hashlib.sha256(f"{path}\n{TEXT}".encode()).hexdigest()

    assert read(client, "github.update_pull_request") == (TEXT, "CONTRIBUTING.md")  # the gate keeps the `404`
    assert asyncio.run(rule_at("1" * 40))[1] == digest("CONTRIBUTING.md")  # tip T1
    assert github.asked(LISTING) == 2  # the watch asked the path despite the kept `404`
    github.path = ".github/CONTRIBUTING.md"  # added on the base: tip T2, inside the window
    clock[0] = NOW + 1
    assert asyncio.run(rule_at("2" * 40))[1] == digest(".github/CONTRIBUTING.md")  # the new rule at once
    assert read(client, "github.update_pull_request") == (TEXT, ".github/CONTRIBUTING.md")  # its find ended the 404


def test_a_kept_entry_counts_against_the_cache_s_bytes() -> None:
    github, clock = GitHub("nowhere.md"), [NOW]
    client = client_of(github, clock)
    read(client)
    keys = [key for key in client.cache.entries if key[1].startswith(pull_text.ABSENT)]
    assert len(keys) == 3
    assert all(client.cache.entries[key].size == len(key[1].encode()) > 0 for key in keys)
    assert client.cache.size == sum(entry.size for entry in client.cache.entries.values())
    small = quota.ResponseCache(limit=client.cache.entries[keys[0]].size * 2)
    for key in keys:
        small.put(key, client.cache.entries[key])
    assert list(small.entries) == keys[1:]  # the byte bound drops the oldest kept entry


def test_a_double_of_the_client_keeps_nothing() -> None:
    class Double:
        def __init__(self) -> None:
            self.asked: list[str] = []

        async def request(self, method: str, path: str, **_: Any) -> Any:
            self.asked.append(path)
            raise GitHubError("not_found", status=404)

    double = Double()
    asyncio.run(pull_text.contributing(double, "o/r", "develop"))  # type: ignore[arg-type]
    asyncio.run(pull_text.contributing(double, "o/r", "develop"))  # type: ignore[arg-type]
    assert len(double.asked) == 6
