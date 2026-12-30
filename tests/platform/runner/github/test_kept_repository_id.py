"""Review 1 of #4448, finding 2: a repository answer the response cache gives again without asking GitHub
(`GitHubResponse.kept`, the fresh window of `GET /repos/{r}`) keeps its `id`, marked `ops.KEPT_ID`. Such an ID
excludes only a pull request of another ID whose head names no repository; else the names decide (Review 2 of #4454,
`contexts.store.pull_of_branch`): the repository may have been deleted and made anew under its name since. No request
is added: an answer GitHub gave now, also one it confirmed with `304`, carries no mark and decides both ways."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from agent_runner.github import access, fork, ops
from agent_runner.github.client import GitHubResponse, GitHubSettings

REPO = "example-org/hello"
ANSWER = {"id": 7, "full_name": REPO, "permissions": {"push": True}, "size": 1, "html_url": "https://github.example/x"}
MEMBER = "member"
FORK_ANSWER = {
    "id": 5,
    "full_name": f"{MEMBER}/hello",
    "fork": True,
    "parent": {"full_name": REPO},
    "owner": {"login": MEMBER},
    "permissions": {"push": True},
    "size": 1,  # a repository with content: only its answer is kept fresh (`quota.keeps`)
    "html_url": f"https://github.example/{MEMBER}/hello",
}
READ_ONLY = {**ANSWER, "permissions": {"pull": True, "push": False}}


def settings(asked: list[str]) -> GitHubSettings:
    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        if request.url.path == "/user":
            return httpx.Response(200, json={"login": MEMBER})
        found = FORK_ANSWER if request.url.path == f"/repos/{MEMBER}/hello" else ANSWER
        return httpx.Response(200, json=found, headers={"etag": '"v1"'})

    return GitHubSettings(
        api_url="https://api.github.example",
        web_url="https://github.example",
        client_id="c",
        wall=lambda: 1_800_000_000.0,
        sleep=asyncio.sleep,
        transport=httpx.MockTransport(answer),
    )


def test_a_kept_repository_answer_keeps_its_id_marked() -> None:
    asked: list[str] = []

    async def main() -> tuple[Any, ...]:
        async with settings(asked).client("ghp_" + "a" * 36) as github:  # a classic token (not a secret)
            first = await github.request("GET", f"/repos/{REPO}")
            again = await github.request("GET", f"/repos/{REPO}")
            repository = await access.repository(github, REPO)
        return first, again, repository

    first, again, repository = asyncio.run(main())
    assert asked.count(f"/repos/{REPO}") == 1  # no request added: the kept answer is given again as before
    assert (first.kept, again.kept) == (False, True)
    assert ops.confirmed(first) == ANSWER
    assert not ops.kept_id(ops.confirmed(first))
    assert ops.confirmed(again) == {**ANSWER, ops.KEPT_ID: True}
    assert ops.repo_id(repository) == 7
    assert ops.kept_id(repository)


def test_the_fork_found_by_its_name_keeps_the_mark_of_a_kept_id() -> None:
    """Red at fd2daf35 (Review 2 of #4448, finding 3, MEDIUM): the search for the fork takes `GET /repos/{login}/{name}`
    as a shortcut and returned its raw answer, so an ID the response cache kept lost its mark: the fork's kept ID 5
    then excluded the pull request of a fork made anew under its name with ID 6. The shortcut marks it as the fork list
    does; the route of a write keeps the mark (`id_kept`), and no request is added."""
    asked: list[str] = []

    async def main() -> tuple[Any, ...]:
        async with settings(asked).client("ghp_" + "a" * 36) as github:  # a classic token (not a secret)
            first = await fork.route(github, REPO, READ_ONLY)
            again = await fork.route(github, REPO, READ_ONLY)
        return first, again

    first, again = asyncio.run(main())
    assert first is not None
    assert again is not None
    assert asked.count(f"/repos/{MEMBER}/hello") == 1
    assert (first["repo"], first["id"], again["repo"], again["id"]) == (f"{MEMBER}/hello", 5, f"{MEMBER}/hello", 5)
    assert not ops.kept_id(first)
    assert ops.kept_id(again)


def test_an_answer_github_gave_carries_no_mark() -> None:
    headers = httpx.Headers({})
    assert not ops.kept_id(ops.confirmed(GitHubResponse(200, dict(ANSWER), headers)))
    assert ops.kept_id(ops.confirmed(GitHubResponse(200, dict(ANSWER), headers, kept=True)))
    without = {key: value for key, value in ANSWER.items() if key != "id"}
    assert not ops.kept_id(ops.confirmed(GitHubResponse(200, dict(without), headers, kept=True)))
