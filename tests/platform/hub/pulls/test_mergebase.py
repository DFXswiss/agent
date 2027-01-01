"""The synchronizer's read of the merge base of a head (`agent_hub.pulls.mergebase.read`) at GitHub's double; the pass
that keeps it runs in `tests/platform/hub/cicontrol/test_controller.py`."""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

import httpx
import pytest

from agent_hub.pulls import mergebase
from agent_hub.pulls.github_app import GitHubApp, GitHubAppError
from tests.platform.hub.pulls.test_github_app import GitHub, app, app_credentials, clock, github, key, refusal

__all__ = ["app", "app_credentials", "clock", "github", "key"]
REPO = "example-org/example-repo"
HEAD, FOUND = "a" * 40, "d" * 40


def read(app: GitHubApp, github: GitHub, base: str, answer: httpx.Response) -> str:
    github.token()
    github.queue(f"/repos/{REPO}/compare/{base}...{HEAD}", answer)
    return asyncio.run(mergebase.read(app, mergebase.Due(UUID(int=1), REPO, base, HEAD)))


@pytest.mark.parametrize(
    ("base", "escaped"), [("develop", b"develop"), ("release/2027.1", b"release%2F2027.1"), ("fix#1", b"fix%231")]
)
def test_the_base_branch_is_compared_by_its_name_with_one_commit(
    app: GitHubApp, github: GitHub, base: str, escaped: bytes
) -> None:
    answer = httpx.Response(200, json={"merge_base_commit": {"sha": FOUND}, "files": []}, headers={"etag": '"one"'})
    assert read(app, github, base, answer) == FOUND
    asked = f"/repos/{REPO}/compare/".encode() + escaped + f"...{HEAD}?per_page=1".encode()
    assert github.requests[-1].url.raw_path == asked
    assert not list(app.etags)  # no patch stays in the process (E-67)


@pytest.mark.parametrize(
    "body", [{}, [], {"merge_base_commit": None}, {"merge_base_commit": {"sha": "develop"}}, {"merge_base_commit": {}}]
)
def test_an_answer_without_a_commit_names_no_merge_base(app: GitHubApp, github: GitHub, body: Any) -> None:
    with pytest.raises(GitHubAppError) as raised:
        read(app, github, "develop", httpx.Response(200, json=body))
    assert raised.value.code == "invalid_answer"


def test_a_refused_comparison_is_raised(app: GitHubApp, github: GitHub) -> None:
    with pytest.raises(GitHubAppError) as raised:
        read(app, github, "develop", refusal(404, "Not Found"))
    assert raised.value.status == 404
