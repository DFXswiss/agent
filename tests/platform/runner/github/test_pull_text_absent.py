"""A missing `CONTRIBUTING.md` path is not asked again while its `404` is kept (`pull_text.contributing`, module
docstring "A missing path", 2026-12-23).

GitHub is `httpx.MockTransport`; no request leaves the test.
"""

from __future__ import annotations

import asyncio
import base64
from typing import Any

import httpx

from agent_runner.github import pull_text, quota
from agent_runner.github.client import GitHubClient, GitHubError, RateGate

NOW = 1_800_000_000.0
ETAG = '"contributing"'
TEXT = "# Contributing\n"
PROBE = "/repos/o/r/contents/.github/CONTRIBUTING.md"
ROOT = "/repos/o/r/contents/CONTRIBUTING.md"


class GitHub:
    """GitHub with the file at `path`: every request it saw (path, ref), a `304` for the file's `ETag`."""

    def __init__(self, path: str) -> None:
        self.path = path
        self.seen: list[tuple[str, str | None]] = []

    def answer(self, request: httpx.Request) -> httpx.Response:
        self.seen.append((request.url.path, request.url.params.get("ref")))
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
    assert github.asked(PROBE) == 1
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
    assert github.asked(PROBE) == 3
    github.path = ".github/CONTRIBUTING.md"  # added on the base
    assert read(client, "github.merge") == (TEXT, ".github/CONTRIBUTING.md")
    assert read(client) == (TEXT, ".github/CONTRIBUTING.md")  # the merge's answer ended the mark at once
    assert github.asked(PROBE) == 5


def test_the_window_ends_the_kept_404() -> None:
    github, clock = GitHub("CONTRIBUTING.md"), [NOW]
    client = client_of(github, clock)
    read(client)
    github.path = ".github/CONTRIBUTING.md"  # added on the base: seen at most one window late
    clock[0] = NOW + quota.FRESH_REPO_S - 1
    assert read(client) is None  # the kept `404` holds, and the root has no file any more
    assert github.asked(PROBE) == 1
    clock[0] = NOW + quota.FRESH_REPO_S
    assert read(client) == (TEXT, ".github/CONTRIBUTING.md")
    assert github.asked(PROBE) == 2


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
    assert [ref for path, ref in github.seen if path == PROBE] == ["develop", "main", None]
    alone = client_of(github, clock, fresh=False)
    read(alone)
    read(alone)
    assert github.asked(PROBE) == 5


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
