"""U-RUN-containment (ADR-1778): a device enrolled to a DEV or STG hub never reaches a real DFX repository.

Every fixture is synthetic and nothing leaves the process: GitHub is a recording `httpx.MockTransport` that fails the
test if a request reaches it where none may, Git is a recording runner that never starts `git`, and the hubs are
invented DNS names of the three environments (ADR-758 section 1).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

import httpx
import pytest

from agent_runner import containment
from agent_runner.central import external
from agent_runner.central.builds import Refused
from agent_runner.github import ops
from agent_runner.github.client import ContainmentRefused, GitHubClient, RateGate, refused_here
from agent_runner.operations.failures import CheckFailed
from agent_runner.vaultuse import web

HUBS = {
    "dev": "https://dev-agent.example.com",
    "stg": "https://stg-agent.example.com",
    "prd": "https://agent.example.com",
}
CONTAINED = ("https://dev-agent.example.com", "https://stg-agent.example.com", "http://localhost:8788", "")
"""Hubs whose devices never reach the real GitHub: DEV, STG, a hub outside the three and one without a URL."""


@pytest.fixture(autouse=True)
def unenrolled() -> Iterator[None]:
    """Every test starts and ends as a process that took no hub."""
    containment._ENROLLED[0] = containment.UNENROLLED
    yield
    containment._ENROLLED[0] = containment.UNENROLLED


class Recorder:
    """A fake GitHub: records every request; answers only where a test allows it."""

    def __init__(self, allow: bool = False) -> None:
        self.seen: list[httpx.Request] = []
        self.allow = allow

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.seen.append(request)
        if not self.allow:
            raise AssertionError(f"a request left the device: {request.method} {request.url.host}")
        return httpx.Response(200, json={"login": "invented"})


def _client(
    github: Recorder, api_url: str = "https://api.github.com", web_url: str = "https://github.com"
) -> GitHubClient:
    async def sleep(_seconds: float) -> None:
        return None

    return GitHubClient(
        api_url=api_url,
        web_url=web_url,
        token="invented-token",
        wall=lambda: 1_800_000_000.0,
        sleep=sleep,
        gate=RateGate(),
        transport=httpx.MockTransport(github),
    )


def _enroll(hub: str) -> None:
    containment._ENROLLED[0] = containment.UNENROLLED
    if hub:
        containment.enroll(hub)
    else:
        containment.enroll(None)


@pytest.mark.parametrize(("environment", "allowed"), [("dev", False), ("stg", False), ("prd", True)])
def test_the_environment_of_the_enrolled_hub(environment: str, allowed: bool) -> None:
    assert containment.enroll(HUBS[environment]) == environment
    assert containment.real_github_allowed() is allowed


@pytest.mark.parametrize("hub", CONTAINED)
def test_every_api_call_download_and_git_fetch_is_refused_outside_prd(hub: str) -> None:
    _enroll(hub)
    github = Recorder()

    async def every(client: GitHubClient) -> list[str]:
        refused: list[str] = []
        calls = (
            lambda: client.request("GET", "/repos/invented-org/invented-core"),
            lambda: client.request("POST", "/repos/invented-org/invented-core/statuses/" + "b" * 40, body={}),
            lambda: client.download("/repos/invented-org/invented-core/tarball/main", lambda _chunk: None, max_bytes=9),
            lambda: client.upload_pack("invented-org/invented-core", b"0000", lambda _chunk: None),
        )
        for call in calls:
            try:
                await call()
            except ContainmentRefused as error:
                refused.append(error.refusal)
        await client.aclose()
        return refused

    refused = asyncio.run(every(_client(github)))
    assert len(refused) == 4
    assert all(text.startswith(containment.REFUSED) and "ADR-1778" in text for text in refused)
    assert github.seen == []


def test_a_refusal_is_the_clients_own_and_becomes_rights_denied() -> None:
    _enroll(HUBS["dev"])
    error = ContainmentRefused("real_github_refused: x")
    assert refused_here(error)
    assert (error.kind, error.retryable) == ("forbidden", False)
    failed = ops.failure(error)
    assert failed.code == "rights_denied"


@pytest.mark.parametrize("hub", CONTAINED)
def test_a_double_of_github_still_answers_outside_prd(hub: str) -> None:
    """The isolated fixtures of DEV and STG: a GitHub double on a host of its own is no real GitHub."""
    _enroll(hub)
    github = Recorder(allow=True)

    async def read() -> int:
        client = _client(github, "https://api.github.invented.test", "https://github.invented.test")
        try:
            return (await client.request("GET", "/user")).status
        finally:
            await client.aclose()

    assert asyncio.run(read()) == 200
    assert [request.url.host for request in github.seen] == ["api.github.invented.test"]


def test_prd_still_reaches_github() -> None:
    _enroll(HUBS["prd"])
    github = Recorder(allow=True)

    async def read() -> int:
        client = _client(github)
        try:
            return (await client.request("GET", "/user")).status
        finally:
            await client.aclose()

    assert asyncio.run(read()) == 200
    assert [request.url.host for request in github.seen] == ["api.github.com"]


@pytest.mark.parametrize("hub", CONTAINED)
def test_an_external_build_runs_no_git_against_github_outside_prd(hub: str, tmp_path: Path) -> None:
    _enroll(hub)
    ran: list[list[str]] = []

    def run(argv: Sequence[str], _cwd: Path | None) -> str:
        ran.append(list(argv))
        return ""

    git = external.Git(run=run)
    calls: tuple[Callable[[], object], ...] = (
        lambda: git.resolve("https://github.com/invented-org/invented-source.git", "v1"),
        lambda: git.fetch("https://github.com/invented-org/invented-source.git", "c" * 40, tmp_path / "source"),
    )
    for call in calls:
        with pytest.raises(Refused) as refused:
            call()
        assert refused.value.code == external.SOURCE_NOT_ALLOWED
    assert ran == []
    assert not (tmp_path / "source").exists()


@pytest.mark.parametrize("hub", CONTAINED)
def test_a_web_request_to_github_is_refused_before_any_secret_is_placed(hub: str) -> None:
    _enroll(hub)
    with pytest.raises(CheckFailed) as refused:
        web.check({"url": "https://api.github.com/repos/invented-org/invented-core", "method": "GET"})
    assert refused.value.code == "rights_denied"
    web.check({"url": "https://api.invented.test/v1/accounts", "method": "GET"})  # any other address passes


def test_a_process_that_took_no_hub_is_not_judged() -> None:
    """A tool or test without the device's configuration acts on no hub's order (`containment` module docstring)."""
    assert containment.environment() == containment.UNENROLLED
    assert containment.real_github_allowed()
    containment.check("https://api.github.com/x")
