"""U-RUN-github (KOR-51, ADR-692): `merge.checks_of` - the state of `github.get_checks`, the brief
`github.get_pull_request` and the gate of `github.merge` - reads every page of a commit's check runs. A commit can carry
far more than a hundred of them (every run of a workflow on `issue_comment` or `schedule` adds one to the default
branch's tip, the head of its release pull request); a failed run on a later page must not leave the state `success`,
and a commit with more than `CHECKS_SHOWN` runs is refused instead of judged on a part of them."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from agent_runner.github import merge
from agent_runner.github.client import GitHubClient, GitHubError, RateGate

REPO = "o/r"
HEAD = "a" * 40
API = "https://api.mock"


def run(index: int, conclusion: str = "success") -> dict[str, Any]:
    return {"id": index, "name": f"check {index}", "status": "completed", "conclusion": conclusion}


def github(pages: list[list[Any]], statuses: Any = None) -> tuple[GitHubClient, list[str]]:
    """A mocked GitHub that serves the check runs of `HEAD` in `pages` (a `Link: rel="next"` on every page but the
    last) and its combined status with `statuses`."""
    seen: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if request.url.path == f"/repos/{REPO}/commits/{HEAD}/status":
            return httpx.Response(200, json={"sha": HEAD, "statuses": [] if statuses is None else statuses})
        assert request.url.path == f"/repos/{REPO}/commits/{HEAD}/check-runs"
        page = int(request.url.params.get("page", "1"))
        headers = {}
        if page < len(pages):
            headers["link"] = f'<{API}/repos/{REPO}/commits/{HEAD}/check-runs?per_page=100&page={page + 1}>; rel="next"'
        body = {"total_count": sum(map(len, pages)), "check_runs": pages[page - 1]}
        return httpx.Response(200, json=body, headers=headers)

    client = GitHubClient(
        api_url=API,
        web_url="https://github.mock",
        token="ghs_x",
        wall=lambda: 1_800_000_000.0,
        sleep=asyncio.sleep,
        gate=RateGate(),
        transport=httpx.MockTransport(answer),
    )
    return client, seen


def checks(client: GitHubClient) -> dict[str, Any]:
    found: dict[str, Any] = asyncio.run(merge.checks_of(client, REPO, HEAD))
    return found


def test_a_failed_run_on_a_later_page_is_not_missed() -> None:
    pages = [[run(index) for index in range(100)], [run(100), run(101, "failure")]]
    client, seen = github(pages)
    found = checks(client)
    assert found["state"] == "failure"
    assert len(found["check_runs"]) == 102
    assert found["truncated"] is False
    assert sum("/check-runs" in url for url in seen) == 2


def test_one_page_is_one_request_and_green_stays_green() -> None:
    client, seen = github([[run(1), run(2, "skipped")]])
    found = checks(client)
    assert (found["state"], found["sha"]) == ("success", HEAD)
    assert sum("/check-runs" in url for url in seen) == 1


def test_a_commit_with_more_runs_than_the_contract_shows_is_refused() -> None:
    pages = [[run(page * 100 + index) for index in range(100)] for page in range(merge.CHECKS_SHOWN // 100 + 1)]
    client, _seen = github(pages)
    with pytest.raises(GitHubError) as refused:
        checks(client)
    assert refused.value.kind == "invalid_response"


@pytest.mark.parametrize(
    ("make", "kind"),
    [
        (lambda: github([[run(1)]], statuses="not a list"), "invalid_response"),
        (lambda: github([["not an object"]]), "invalid_response"),
    ],
)
def test_a_malformed_answer_is_refused(make: Callable[[], tuple[GitHubClient, list[str]]], kind: str) -> None:
    client, _seen = make()
    with pytest.raises(GitHubError) as refused:
        checks(client)
    assert refused.value.kind == kind
