"""U-RUN-github ADR-798 amendment of 2026-12-23: the repository's own answer stays fresh across what cannot change it.

On 2026-12-23 `GET /repos/{r}` was 767 of 6 919 counted `core` requests of the App installation in 70 minutes (about
657 an hour, 11 %): every pre-check reads it, and its fresh window (`quota.FRESH_REPO_S`, `quota.FRESH_LIVE_S`) ended
on every write of the daemon to the repository and on every `push` event, which in DFXswiss/agent come several hundred
times an hour. Its readers take only facts that no push and no write to the repository's content changes
(`quota.FACTS`), so only a write that may change them (`quota.changes_facts`) and the window end it now. Each test is
red on the old state, except those that pin what stays: the window, a write of the facts, the checks of a commit and
`github.merge`.
"""

from __future__ import annotations

import asyncio
import itertools
from collections.abc import Callable, Coroutine
from typing import Any

import httpx
import pytest

from agent_runner.github import events, quota
from agent_runner.github.client import GitHubClient, GitHubSettings

from .conftest import REPO, TOKEN

PATH = f"/repos/{REPO}"
SHA = "c" * 40
CHECKS = f"{PATH}/commits/{SHA}/check-runs"

CONTENT_WRITES = (
    ("POST", f"{PATH}/git/blobs"),
    ("POST", f"{PATH}/git/trees"),
    ("POST", f"{PATH}/git/commits"),
    ("POST", f"{PATH}/git/refs"),
    ("PATCH", f"{PATH}/git/refs/heads/feature"),
    ("POST", f"{PATH}/issues/1/comments"),
    ("POST", f"{PATH}/issues/1/labels"),
    ("PATCH", f"{PATH}/issues/1"),
    ("POST", f"{PATH}/pulls"),
    ("PATCH", f"{PATH}/pulls/1"),
    ("PUT", f"{PATH}/pulls/1/merge"),
    ("POST", f"{PATH}/statuses/{SHA}"),
    ("POST", f"{PATH}/check-runs"),
    ("PATCH", f"{PATH}/check-runs/7"),
    ("POST", f"{PATH}/actions/workflows/pr.yml/dispatches"),
)
FACT_WRITES = (
    ("PATCH", PATH),
    ("POST", f"{PATH}/forks"),
    ("POST", f"{PATH}/merge-upstream"),
    ("PUT", f"{PATH}/collaborators/someone"),
    ("POST", f"{PATH}/transfer"),
)


class World:
    """A GitHub that answers every read with a new `ETag` (as `pushed_at` moves with every push) and counts what was
    sent; its clock is the clients' wall clock."""

    def __init__(self) -> None:
        self.now = 1000.0
        self.sent: list[str] = []
        self.counter = itertools.count(1)
        self.settings = GitHubSettings(
            api_url="https://api.example",
            web_url="https://example",
            client_id=None,
            wall=lambda: self.now,
            sleep=asyncio.sleep,
            transport=httpx.MockTransport(self.handle),
        )

    async def handle(self, request: httpx.Request) -> httpx.Response:
        self.sent.append(f"{request.method} {request.url.path}")
        if request.method != "GET":
            return httpx.Response(201, json={})
        body: dict[str, Any] = {"full_name": REPO, "default_branch": "main", "permissions": {"push": True}}
        if request.url.path == CHECKS:
            body = {"total_count": 0, "check_runs": []}
        return httpx.Response(200, json=body, headers={"etag": f'"{next(self.counter)}"'})

    def client(self) -> GitHubClient:
        return self.settings.client(TOKEN, "account:101")

    def reads(self, path: str) -> int:
        return self.sent.count(f"GET {path}")

    def fresh(self, endpoint: str) -> int:
        return sum(value for key, value in self.settings.meter.calls.items() if key[1:] == (endpoint, "fresh"))


def run(body: Callable[[World], Coroutine[Any, Any, None]]) -> World:
    world = World()
    asyncio.run(body(world))
    return world


def test_a_write_names_whether_it_may_change_the_repository_s_facts() -> None:
    for _method, path in CONTENT_WRITES:
        assert not quota.changes_facts(path), path
    for _method, path in FACT_WRITES:
        assert quota.changes_facts(path), path
    assert quota.changes_facts(f"{PATH}/")
    assert quota.changes_facts("/user")
    assert quota.scope_of(PATH) == quota.FACTS
    assert quota.scope_of(f"{PATH}/pulls/1") is None
    assert quota.scope_of(CHECKS) == f"sha:{SHA}"


def test_an_own_content_write_keeps_the_repository_answer_fresh() -> None:
    async def body(world: World) -> None:
        async with world.client() as client:
            await client.request("GET", PATH)
            for method, path in CONTENT_WRITES:
                # a pull request opened or changed as a draft: the Ready rule lets it through (ADR-1298)
                await client.request(method, path, body={"draft": True} if "/pulls" in path else {})
                assert (await client.request("GET", PATH)).data["default_branch"] == "main"

    world = run(body)
    assert world.reads(PATH) == 1
    assert world.fresh("GET /repos/{r}") == len(CONTENT_WRITES)


@pytest.mark.parametrize(("method", "path"), FACT_WRITES)
def test_a_write_that_may_change_the_facts_ends_the_repository_answer(method: str, path: str) -> None:
    async def body(world: World) -> None:
        async with world.client() as client:
            await client.request("GET", PATH)
            await client.request("GET", PATH)
            await client.request(method, path, body={})
            await client.request("GET", PATH)

    assert run(body).reads(PATH) == 2


def test_a_push_event_keeps_the_repository_answer_and_ends_the_checks() -> None:
    async def body(world: World) -> None:
        async with world.client() as client:
            await client.request("GET", PATH)
            await client.request("GET", CHECKS)
            push = {"seq": 1, "event": "push", "repo": REPO, "head_sha": SHA}
            assert events.apply(world.settings.cache, events.Waiters(), push) == (False, True)
            await client.request("GET", PATH)
            await client.request("GET", CHECKS)

    world = run(body)
    assert world.reads(PATH) == 1
    assert world.reads(CHECKS) == 2


def test_while_webhooks_are_live_each_expiry_of_the_repository_answer_is_a_fallback_read() -> None:
    """The side effect of 2026-12-23: no event ends the repository's own answer, so every expiry of its live window
    counts in `agent_runner_github_fallback_reads_total{endpoint="GET /repos/{r}"}`."""

    async def body(world: World) -> None:
        world.settings.cache.set_live([REPO.split("/")[0].lower()], world.now + 10 * quota.FRESH_LIVE_S)
        async with world.client() as client:
            await client.request("GET", PATH)
            push = {"seq": 1, "event": "push", "repo": REPO, "head_sha": SHA}
            events.apply(world.settings.cache, events.Waiters(), push)
            world.now += quota.FRESH_LIVE_S
            await client.request("GET", PATH)

    world = run(body)
    assert world.reads(PATH) == 2
    assert world.settings.meter.fallbacks == {"GET /repos/{r}": 1}


def test_the_window_still_ends_the_repository_answer() -> None:
    async def body(world: World) -> None:
        async with world.client() as client:
            await client.request("GET", PATH)
            world.now += quota.FRESH_REPO_S - 1
            await client.request("GET", PATH)
            world.now += 1  # FRESH_REPO_S after the read: asked again
            await client.request("GET", PATH)
            world.settings.cache.set_live([REPO.split("/")[0].lower()], world.now + 10 * quota.FRESH_LIVE_S)
            world.now += quota.FRESH_LIVE_S - 1  # live webhooks: the slow window
            await client.request("GET", PATH)
            world.now += 1
            await client.request("GET", PATH)

    assert run(body).reads(PATH) == 3


def test_every_write_still_ends_the_checks_of_a_commit() -> None:
    async def body(world: World) -> None:
        async with world.client() as client:
            await client.request("GET", CHECKS)
            await client.request("GET", CHECKS)
            await client.request("POST", f"{PATH}/issues/1/comments", body={})
            await client.request("GET", CHECKS)
            await client.request("POST", f"{PATH}/git/blobs", body={})
            await client.request("GET", CHECKS)

    assert run(body).reads(CHECKS) == 3


def test_the_gates_of_a_merge_still_always_ask() -> None:
    async def body(world: World) -> None:
        token = quota.CALLER.set(("github.merge", "s"))
        try:
            async with world.client() as client:
                for _ in range(3):
                    await client.request("GET", PATH)
                    await client.request("GET", CHECKS)
        finally:
            quota.CALLER.reset(token)

    world = run(body)
    assert (world.reads(PATH), world.reads(CHECKS)) == (3, 3)


def test_a_person_s_token_without_push_is_still_never_fresh() -> None:
    async def body(world: World) -> None:
        async def handle(request: httpx.Request) -> httpx.Response:
            world.sent.append(f"{request.method} {request.url.path}")
            return httpx.Response(200, json={"permissions": {"push": False}}, headers={"etag": f'"{len(world.sent)}"'})

        world.settings.transport = httpx.MockTransport(handle)
        async with world.client() as client:
            await client.request("GET", PATH)
            await client.request("GET", PATH)

    assert run(body).reads(PATH) == 2
