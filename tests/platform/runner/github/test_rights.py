"""U-RUN-github (ADR-2032 S9, `agent_runner.github.rights`): what the device keeps of GitHub's answers as the proof
of an account's right to a read, by token, repository and read, and what a reading operation is registered for."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from agent_runner.github import quota, rights
from agent_runner.github.client import GitHubClient, GitHubError, RateGate
from agent_runner.github.quota import ResponseCache

SHA = "a" * 40


@pytest.mark.parametrize(
    ("path", "read"),
    [
        ("/pulls", rights.PULLS),
        ("/pulls/7", rights.PULL),
        ("/pulls/7/reviews", rights.REVIEWS),
        ("/issues/7/comments", rights.COMMENTS),
        ("/commits/feature/x/check-runs", rights.CHECK_RUNS),
        (f"/commits/{SHA}/status", rights.STATUS),
        ("/actions/runs", rights.RUNS),
        ("/pulls/7/files", None),
        ("/actions/runs/7", None),
        ("", None),
    ],
)
def test_the_read_a_path_is(path: str, read: str | None) -> None:
    assert rights.read_of(f"/repos/Octo/Repo{path}") == (None if read is None else ("octo/repo", read))
    assert rights.read_of(f"/orgs/octo{path}") is None


def field(op_type: str, **params: Any) -> dict[str, str]:
    return rights.field(op_type, {"repo": "Octo/Repo", **params}, enabled=True)


def test_what_an_operation_is_registered_for() -> None:
    """The same bytes as the hub's (`tests/platform/hub/operations/test_mirror_target.py` names the same digest)."""
    number = "900f90a539cc16accd22fecb13a4f859e9aaf8be502e296433f1c8bf791105ae"
    for op_type in ("github.get_pull_request", "github.list_reviews", "github.get_job_logs"):
        assert field(op_type, number=7) == {"mirror_target": number}
    ref = rights.target("octo/repo", "ref", "feature/x")
    for op_type in ("github.get_checks", "github.get_job_logs"):
        assert field(op_type, ref="feature/x") == {"mirror_target": ref}
    assert field("github.list_pull_requests") == {"mirror_target": rights.target("octo/repo", "repository")}
    assert len({number, ref, rights.target("octo/repo", "ref", 7), rights.target("octo/other", "number", 7)}) == 4
    assert field("github.get_job_logs", run_id=9) == {}  # one run is read at GitHub
    assert field("github.push", number=7) == {}
    assert rights.field("github.get_pull_request", {"repo": "o/r", "number": 7}, enabled=False) == {}


@pytest.mark.parametrize(
    ("desired", "takes"),
    [
        (None, False),
        ({}, False),
        ({"limits": {"api": rights.HUB_API - 1}}, False),
        ({"limits": {"api": True}}, False),
        ({"limits": {"api": rights.HUB_API}}, True),
    ],
)
def test_the_hub_that_takes_the_target(desired: Any, takes: bool) -> None:
    assert rights.hub_takes(desired) is takes


class Clock:
    now = 1000.0

    def __call__(self) -> float:
        return self.now


def with_client(answer: Callable[[httpx.Request], httpx.Response], body: Any, cache: ResponseCache, clock: Any) -> None:
    async def main() -> None:
        async with GitHubClient(
            api_url="https://api.example",
            web_url="https://github.example",
            token="token-of-an-account",
            wall=clock,
            sleep=asyncio.sleep,
            gate=RateGate(),
            transport=httpx.MockTransport(answer),
            cache=cache,
        ) as client:
            await body(client)

    asyncio.run(main())


def test_only_an_answer_of_github_proves_a_right() -> None:
    clock, cache, status = Clock(), ResponseCache(), [200]

    def answer(request: httpx.Request) -> httpx.Response:
        if status[0] == 200 and "if-none-match" in request.headers:
            return httpx.Response(304)
        return httpx.Response(status[0], json={"number": 7}, headers={"etag": '"1"'})

    async def body(client: GitHubClient) -> None:
        async def read(path: str = "/repos/Octo/Repo/pulls/7") -> None:
            await client.request("GET", path)

        assert client.right_age("octo/repo", (rights.PULL,)) is None
        await read()
        assert client.right_age("Octo/Repo", (rights.PULL,)) == 0
        assert client.right_age("octo/other", (rights.PULL,)) is None
        assert client.right_age("octo/repo", (rights.PULL, rights.REVIEWS)) is None  # each of them
        clock.now += 30.5
        assert client.right_age("octo/repo", (rights.PULL,)) == 31
        await read("/repos/octo/repo/pulls/7/reviews")
        assert client.right_age("octo/repo", (rights.PULL, rights.REVIEWS)) == 31  # the older one
        await read()  # GitHub confirms with 304
        assert client.right_age("octo/repo", (rights.PULL,)) == 0
        clock.now -= 1
        assert client.right_age("octo/repo", (rights.PULL,)) is None  # a clock set back proves nothing
        clock.now += 1
        client._token_key = "another-token"
        assert client.right_age("octo/repo", (rights.PULL,)) is None
        client._token_key = quota.token_key("token-of-an-account")
        for refused in (502, 403):
            status[0] = refused
            with pytest.raises(GitHubError):
                await read()
            assert (client.right_age("octo/repo", (rights.PULL,)) is None) is (refused == 403)
        assert client.right_age("octo/repo", (rights.REVIEWS,)) == 0

    with_client(answer, body, cache, clock)


def test_the_proofs_are_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(quota, "RIGHTS_KEPT", 2)
    cache = ResponseCache()
    for name in ("a", "b", "a", "c"):
        cache.proved(("token", name, rights.PULL), 1.0)
    assert [key[1] for key in cache.rights] == ["a", "c"]
    cache.clear()
    assert not cache.rights
