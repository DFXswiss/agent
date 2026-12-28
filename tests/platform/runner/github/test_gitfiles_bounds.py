"""U-RUN-github: what the reads of single files and of the paths a branch changed cost of the REST quota (ADR-370
addendum of 2026-12-26, amendment of #3066, whose table these figures are): each in a daemon that keeps nothing yet,
once with the Git protocol and once without it, with the same result."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

import pytest

from agent_runner.ci import github as ci_github
from agent_runner.github import absent, approval_policy, migration_numbers, pull_text
from agent_runner.github.client import GitHubClient

from .conftest import REPO
from .run10_kit import no_git, rest, world
from .test_gitsend import in_double
from .test_merge_base import advance

FILES = {
    "CONTRIBUTING.md": "# Contributing\n",
    ".github/workflows/ci.yml": "on: push\n",
    ".agent/ci.json": "{}",
    migration_numbers.SERIES_PATH: json.dumps({"series": [{"name": "db", "dir": "db"}]}),
    "db/V1__one.sql": "select 1;\n",
}


async def rule(github: GitHubClient) -> object:
    return await pull_text.contributing(github, REPO, "main")


async def markdown(github: GitHubClient) -> object:
    return await pull_text.compared(github, REPO, "main", "docs")


async def definition(github: GitHubClient) -> object:
    return await ci_github.read_definition(github, REPO, "main")


async def series(github: GitHubClient) -> object:
    found = await migration_numbers.read_series(github, REPO, "main")
    return [await migration_numbers.read_listing(github, REPO, "main", item.dir) for item in found]


async def override(github: GitHubClient) -> object:
    return await absent.contents(github, REPO, approval_policy.OVERRIDE_PATH, "main")


READS: list[tuple[Callable[[GitHubClient], Awaitable[object]], object, int]] = [
    (rule, ("# Contributing\n", "CONTRIBUTING.md"), 2),
    (markdown, True, 1),
    (definition, b"{}", 1),
    (series, [("V1__one.sql",)], 3),
    (override, None, 1),
]


@pytest.mark.parametrize(("read", "expected", "before"), READS, ids=lambda value: getattr(value, "__name__", ""))
@pytest.mark.parametrize("git", [True, False], ids=["git", "rest"])
def test_a_file_costs_no_counted_request(
    start_github: Any,
    monkeypatch: pytest.MonkeyPatch,
    read: Callable[[GitHubClient], Awaitable[object]],
    expected: object,
    before: int,
    *,
    git: bool,
) -> None:
    if not git:
        no_git(monkeypatch)
    seen: list[str] = []

    async def body(github: GitHubClient, found: Any) -> None:
        advance(double, "main", FILES)
        found.refs["refs/heads/docs"] = found.refs["refs/heads/main"]
        advance(double, "docs", {"README.md": "new\n"})
        start = len(double.paths())
        assert await read(github) == expected
        seen.extend(rest(double.paths()[start:]))

    double = start_github(world=world())
    in_double(lambda **_kw: double, body)
    assert len(seen) == (0 if git else before), seen
