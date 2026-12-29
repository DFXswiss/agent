"""Review 2 of #4439, finding 3: a repository answer the response cache gives again without asking GitHub
(`GitHubResponse.kept`, the fresh window of `GET /repos/{r}`) may name the ID of a repository deleted and made anew
under its name since. Nothing of the operation confirms it, so `ops.confirmed` leaves its `id` out: the pre-checks of
`github.push` and `github.rebase` (`access.repository`) and the search for a fork (`fork.find`) name no `repo_id`
then, the write no `head_repo_id`, and the names decide (`contexts.store.pull_of_branch`). No request is added: an
answer GitHub gave now, also one it confirmed with `304`, keeps its ID."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from agent_runner.github import access, ops
from agent_runner.github.client import GitHubResponse, GitHubSettings

REPO = "example-org/hello"
ANSWER = {"id": 7, "full_name": REPO, "permissions": {"push": True}, "size": 1, "html_url": "https://github.example/x"}


def settings(asked: list[str]) -> GitHubSettings:
    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request.url.path)
        return httpx.Response(200, json=ANSWER, headers={"etag": '"v1"'})

    return GitHubSettings(
        api_url="https://api.github.example",
        web_url="https://github.example",
        client_id="c",
        wall=lambda: 1_800_000_000.0,
        sleep=asyncio.sleep,
        transport=httpx.MockTransport(answer),
    )


def test_a_kept_repository_answer_names_no_id() -> None:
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
    assert ops.confirmed(first)["id"] == 7
    assert "id" not in ops.confirmed(again)
    assert ops.confirmed(again) == {key: value for key, value in ANSWER.items() if key != "id"}
    assert "id" not in repository
    assert ops.repo_id(repository) is None


def test_an_answer_github_gave_keeps_its_id() -> None:
    headers = httpx.Headers({})
    assert ops.confirmed(GitHubResponse(200, dict(ANSWER), headers))["id"] == 7
    assert "id" not in ops.confirmed(GitHubResponse(200, dict(ANSWER), headers, kept=True))
