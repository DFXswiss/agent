"""ADR-2039: no branch and no pull request starts with merge conflicts (`agent_runner.github.start_conflicts`).

The incident of 2026-12-22 replayed against the GitHub double: a branch created from the branch of an open pull request
that conflicts with `develop` (`pulls-every-open-pr`), and a pull request into `develop` from a branch built on it
(`pulls-age-filter`), are refused with the conflicting file named; the same work from the current `develop` passes.
The incident is also the refused case of stacked work (ADR-2039 section 5a): a branch stacked on a conflicting pull
request's branch. Its passing case: a branch stacked on a conflict-free pull request's branch whose pull request
targets `develop`. Then each point of ADR-2039 section 5 - a starting point that is not `develop` but merges cleanly, a
commit behind `develop`, the adoption of an open pull request, the technical check against a given base that is
another branch (no text recommends such a base), a release pull request that merges cleanly, a back-merge `main` ->
`develop` that merges cleanly and one that conflicts, the conflict-resolution branch that merges the release branch
and passes, a repository without `develop`, a head in the identity's fork - and the unknown state, which is neither
clean nor a conflict, also when a tip cannot be read.
Without the hub's order both executors write as before."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from agent_doubles.github.repos import SeedError
from agent_runner.crypto.ids import uuid7
from agent_runner.github import archives, merge3, merge_base, start_conflicts, tarsafe
from agent_runner.github import branches as branches_module
from agent_runner.github import fork as fork_module
from agent_runner.github.client import GitHubError
from agent_runner.github.executors import EXECUTORS
from agent_runner.operations.extensions import OperationFailed
from agent_runner.operations.failures import MESSAGE_MAX, OPERATION_ERROR_CODES
from agent_runner.operations.rules import BRANCH_MAX
from agent_runner.subagents import guest_features

from ..credentials.kit import ALICE, Env, github_body, kit_env, make_record
from .conftest import REPO, TOKEN, GitHub
from .test_executors import context_for, execute, fails

SECOND = "octo-org/second"
BACK = "octo-org/backmerge"
FORK = "octo-user/hello"
APP = "src/app.py"
MANY = "octo-org/many"
MANY_FILES = merge_base.BLOB_READS_CHEAP + 1
"""More files changed on both sides than `merge_base.BLOB_READS_CHEAP`: the base's contents come from its archive."""
RENAMES = "octo-org/renames"
LINES = "octo-org/lines"
PROTECT = "octo-org/protect"
UNTRUSTED = {
    "one.py": ("a = 0\n\nb = 0\n", "a = 1\n\nb = 0\n", "a = 0\n\nb = 2\n"),
    "two.py": ("x0\n}\ny0\n}\n", "x1\n}\ny0\n}\n", "x0\n}\ny1\n}\n"),
    "three.py": ("p0\n\n\n\nq0\n", "p1\n\n\n\nq0\n", "p0\n\n\n\nq1\n"),
}
"""Per file (ancestor, head, base): two changes one blank line, one closing brace or repeated blank lines apart, which
`git merge-file` merges cleanly (`test_merge3.UNTRUSTED` checks that against git)."""
ODD_NAMES = ("fix#12", "fix%12")
"""Branch names `rules.branch_valid` allows that a path must percent-encode: unencoded, `#` cuts the path and `%`
starts an escape."""
TASK = "01a29df2-b9a0-741e-bc53-d9cc8e202c29"


def _many(n: int) -> str:
    return f"m/{n:02d}.txt"


def world() -> dict[str, Any]:
    """`develop` moved on `src/app.py` after `pulls-every-open-pr` left `main`, which changed the same line: that branch
    conflicts with `develop`, and so does `pulls-age-filter`, built on it with a change of its own (the incident).
    `clean-feature` starts from `develop`, `side` from `main` with a change of another file, `stacked` from the
    conflicting branch. `octo-org/second` has no `develop`: `old` conflicts with its default branch `main`. The fork
    `octo-user/hello` holds `forkwork` (built on the conflicting branch) and `forkclean` (built on `develop`).
    `octo-org/backmerge` holds the back-merges: `main` (a hotfix of another file) merges cleanly into `develop`,
    `staging` changed the line `develop` changed; `resolve-staging`, cut from `develop` before it moved on, merges
    `staging` with that conflict resolved."""
    return {
        "users": [{"login": "octo-user", "id": 101, "name": "Octo User", "email": None, "tokens": [TOKEN]}],
        "repositories": [
            {
                "full_name": REPO,
                "branches": [
                    {
                        "name": "main",
                        "commits": [{"message": "Start.", "files": {"README.md": "hello\n", APP: "x = 1\n"}}],
                    },
                    {"name": "develop", "from": "main", "commits": [{"files": {APP: "x = 2\n"}}]},
                    {"name": "pulls-every-open-pr", "from": "main", "commits": [{"files": {APP: "x = 3\n"}}]},
                    {
                        "name": "pulls-age-filter",
                        "from": "pulls-every-open-pr",
                        "commits": [{"files": {"docs/age.md": "age\n"}}],
                    },
                    {"name": "clean-feature", "from": "develop", "commits": [{"files": {"docs/other.md": "o\n"}}]},
                    {"name": "age-from-develop", "from": "develop", "commits": [{"files": {"docs/age.md": "age\n"}}]},
                    {"name": "at-develop", "from": "develop", "commits": []},
                    {"name": "side", "from": "main", "commits": [{"files": {"README.md": "hello\nside\n"}}]},
                    {"name": "stacked", "from": "pulls-every-open-pr", "commits": [{"files": {"docs/s.md": "s\n"}}]},
                    {"name": "gh-pages", "commits": [{"files": {"index.html": "<p>pages</p>\n"}}]},
                    *(
                        {"name": name, "from": "pulls-every-open-pr", "commits": [{"files": {"docs/h.md": "h\n"}}]}
                        for name in ODD_NAMES
                    ),
                    # stacked on the conflict-free pull request of `clean-feature`, whose unmerged code it needs
                    {
                        "name": "on-clean-feature",
                        "from": "clean-feature",
                        "commits": [{"files": {"docs/other.md": "o\nmore\n"}}],
                    },
                ],
                "pulls": [
                    {
                        "title": "Every open pull request",
                        "head": "pulls-every-open-pr",
                        "base": "develop",
                        "draft": True,
                        "user": "octo-user",
                    },
                    {
                        "title": "Clean feature",
                        "head": "clean-feature",
                        "base": "develop",
                        "draft": True,
                        "user": "octo-user",
                    },
                ],
            },
            {
                "full_name": SECOND,
                "default_branch": "main",
                "branches": [
                    {"name": "start", "commits": [{"files": {APP: "y = 1\n"}}]},
                    {"name": "main", "from": "start", "commits": [{"files": {APP: "y = 2\n"}}]},
                    {"name": "old", "from": "start", "commits": [{"files": {APP: "y = 3\n"}}]},
                ],
            },
            {
                "full_name": BACK,
                "branches": [
                    {"name": "start", "commits": [{"files": {"README.md": "r\n", APP: "z = 1\n"}}]},
                    # develop as it stood when the conflict-resolution branch was cut
                    {"name": "develop-then", "from": "start", "commits": [{"files": {APP: "z = 2\n"}}]},
                    {"name": "main", "from": "start", "commits": [{"files": {"README.md": "r\nhotfix\n"}}]},
                    {"name": "staging", "from": "start", "commits": [{"files": {APP: "z = 9\n"}}]},
                    {
                        "name": "resolve-staging",
                        "from": "develop-then",
                        "commits": [
                            {"message": "Merge staging.", "merge": "staging", "files": {APP: "z = 2\nw = 9\n"}}
                        ],
                    },
                    # develop moved on since, without touching the resolved file
                    {"name": "develop", "from": "develop-then", "commits": [{"files": {"docs/later.md": "l\n"}}]},
                ],
            },
            {
                "full_name": FORK,
                "fork_of": REPO,
                "branches": [
                    {"name": "forkwork", "from": "pulls-every-open-pr", "commits": [{"files": {"docs/f.md": "f\n"}}]},
                    {"name": "forkclean", "from": "develop", "commits": [{"files": {"docs/g.md": "g\n"}}]},
                    # the fork holds the repository's branches as well, also those of `ODD_NAMES`
                ],
            },
            {
                "full_name": MANY,
                "branches": [
                    {"name": "main", "commits": [{"files": {_many(n): f"{n}a\nb\n{n}c\n" for n in range(MANY_FILES)}}]},
                    {
                        "name": "develop",
                        "from": "main",
                        "commits": [{"files": {_many(n): f"{n}A\nb\n{n}c\n" for n in range(MANY_FILES)}}],
                    },
                    {
                        "name": "wide",
                        "from": "main",
                        "commits": [{"files": {_many(n): f"{n}a\nb\n{n}C\n" for n in range(MANY_FILES)}}],
                    },
                ],
            },
            {
                "full_name": RENAMES,
                "branches": [
                    {
                        "name": "main",
                        "commits": [
                            {
                                "files": {
                                    "a.py": "1\n2\n3\n",
                                    "data.bin": "x\u0000y\n",
                                    "app.txt": "p\n",
                                    "AGENTS.md": "a\nb\n",
                                    ".mcp.json": '{"x": 1}\n',
                                    ".gitconfig": "g\u0000a\n",
                                }
                            }
                        ],
                    },
                    # develop renamed a.py to b.py and AGENTS.md to docs/guide.md, and changed the binary files and
                    # a line of app.txt and of .mcp.json
                    {
                        "name": "develop",
                        "from": "main",
                        "commits": [
                            {
                                "files": {
                                    "a.py": None,
                                    "b.py": "1\n2\n3\n",
                                    "data.bin": "x\u0000z\n",
                                    "app.txt": "q\n",
                                    "AGENTS.md": None,
                                    "docs/guide.md": "a\nb\n",
                                    ".mcp.json": '{"x": 2}\n',
                                    ".gitconfig": "g\u0000b\n",
                                }
                            }
                        ],
                    },
                    # protected names (`tarsafe.protected`): the renamed AGENTS.md changed, the same line of
                    # .mcp.json, and the binary .gitconfig changed on both sides
                    {"name": "edit-agents", "from": "main", "commits": [{"files": {"AGENTS.md": "a\nb\nc\n"}}]},
                    {"name": "protected-line", "from": "main", "commits": [{"files": {".mcp.json": '{"x": 3}\n'}}]},
                    {"name": "protected-binary", "from": "main", "commits": [{"files": {".gitconfig": "g\u0000c\n"}}]},
                    # changed the file develop renamed: git merges it cleanly through rename detection
                    {"name": "edit-renamed", "from": "main", "commits": [{"files": {"a.py": "1\n2\n3\n4\n"}}]},
                    # the binary file and the same line of app.txt
                    {
                        "name": "binary-and-line",
                        "from": "main",
                        "commits": [{"files": {"data.bin": "x\u0000w\n", "app.txt": "r\n"}}],
                    },
                ],
            },
            {
                "full_name": LINES,
                "branches": [
                    {"name": "main", "commits": [{"files": {name: o for name, (o, _a, _b) in UNTRUSTED.items()}}]},
                    {
                        "name": "develop",
                        "from": "main",
                        "commits": [{"files": {name: b for name, (_o, _a, b) in UNTRUSTED.items()}}],
                    },
                    # git merges each of these cleanly; the line merge does not trust the regions between the changes
                    {
                        "name": "untrusted",
                        "from": "main",
                        "commits": [{"files": {name: a for name, (_o, a, _b) in UNTRUSTED.items()}}],
                    },
                    # the same line develop changed: a conflict for git as well
                    {"name": "overlap", "from": "main", "commits": [{"files": {"one.py": "a = 0\n\nb = 9\n"}}]},
                ],
            },
            {
                "full_name": PROTECT,
                "branches": [
                    {
                        "name": "main",
                        "commits": [
                            {
                                "files": {
                                    "CLAUDE.md": {"target": "a"},
                                    ".mcp.json": {"target": "x"},
                                    "AGENTS.md": "a\n",
                                    ".gitconfig": "g\n",
                                    "typed.md": "t\n",
                                    "gone.md": "g\n",
                                }
                            }
                        ],
                    },
                    {
                        "name": "develop",
                        "from": "main",
                        "commits": [
                            {
                                "files": {
                                    "CLAUDE.md": {"target": "b"},
                                    ".mcp.json": None,
                                    "AGENTS.md": "b\n",
                                    ".gitconfig": "x" * (merge3.TEXT_LIMIT + 1),
                                    "claude.local.md": "x\n",
                                    "new.txt": "one\n",
                                    "typed.md": {"target": "t"},
                                    "gone.md": None,
                                }
                            }
                        ],
                    },
                    # a link changed on both sides
                    {"name": "p-link", "from": "main", "commits": [{"files": {"CLAUDE.md": {"target": "c"}}}]},
                    # a regular file against a deleted link: the ancestor is no regular file
                    {"name": "p-ancestor", "from": "main", "commits": [{"files": {".mcp.json": "{}\n"}}]},
                    # deleted on the head, changed on the base: it may be a rename
                    {"name": "p-deleted", "from": "main", "commits": [{"files": {"AGENTS.md": None}}]},
                    # changed on both sides, the base's version over the text limit
                    {"name": "p-large", "from": "main", "commits": [{"files": {".gitconfig": "h\n"}}]},
                    # added on both sides with different lines, no ancestor: a protected one and an ordinary one
                    {"name": "p-added", "from": "main", "commits": [{"files": {"claude.local.md": "y\n"}}]},
                    {"name": "added-both", "from": "main", "commits": [{"files": {"new.txt": "two\n"}}]},
                    # a regular file on both sides of which the base made a link: both sides hold it
                    {"name": "p-typed", "from": "main", "commits": [{"files": {"typed.md": "t\nmore\n"}}]},
                    # a regular file the base deleted and the head made a link: the side that kept it is no file
                    {"name": "p-link-gone", "from": "main", "commits": [{"files": {"gone.md": {"target": "g"}}}]},
                ],
            },
        ],
        "installations": [
            {
                "id": 31,
                "account": "octo-org",
                "repositories": [REPO, SECOND, BACK, MANY, RENAMES, LINES, PROTECT],
                "users": ["octo-user"],
            },
            {"id": 32, "account": "octo-user", "repositories": [FORK], "users": ["octo-user"]},
        ],
    }


@pytest.fixture
def double(start_github: Callable[..., GitHub], tmp_path: Path) -> GitHub:
    github = start_github(world=world())
    SCRATCH[0] = tmp_path / "tmp"
    return github


SCRATCH: list[Path] = [Path()]
"""The runner's `tmp_dir` of the test: the merge's contents are kept there while it runs (`snapshot.fresh`)."""


ORDER = {"working_branches": ["develop", ":default"]}
ORDER_NAMES = ("develop", ":default")
"""The hub's order `conflict_free_start` of the device state, as `agent_hub.sessions.conflict_start.order` names it."""


@pytest.fixture(autouse=True)
def ordered() -> Iterator[None]:
    """The hub's order of the device state, forgotten after each test."""
    start_conflicts.take({start_conflicts.FIELD: ORDER})
    yield
    start_conflicts.forget()


def run(dsn: str, github: GitHub, body: Callable[[Env], Awaitable[None]]) -> None:
    async def main() -> None:
        async with kit_env(dsn, github_url=github.url, github_wall=github.clock) as env:
            env.context.config.tmp_dir = SCRATCH[0]
            env.hub.records[(ALICE, "github")] = make_record(github_body(token=TOKEN))
            await env.add_ck()
            await body(env)

    asyncio.run(main())


def refs(github: GitHub, name: str = REPO) -> dict[str, str]:
    owner, repo = name.split("/")
    found = github.double.world.repo(owner, repo)
    return {} if found is None else dict(found.refs)


def pull(head: str, base: str = "develop") -> dict[str, Any]:
    return {"repo": REPO, "head": head, "base": base, "title": "Work", "body": "Text.", "draft": True}


def posted(github: GitHub) -> list[str]:
    return [path for path in github.paths() if path.startswith("POST ")]


def scratches() -> list[str]:
    """The scratch directories of the check (`start_conflicts._merged`) left in the test's `tmp_dir`."""
    return sorted(path.name for path in SCRATCH[0].glob("op-start-*"))


def merge_reads(paths: list[str]) -> list[str]:
    """The reads of a merge's trees (`merge_base.tree_files`) among `paths`."""
    return [path for path in paths if "/git/commits/" in path or "/git/trees/" in path]


def test_the_incident_is_refused_with_its_files_and_current_develop_passes(store_dsn: str, double: GitHub) -> None:
    async def body(env: Env) -> None:
        # the branch of the incident: from the branch of a pull request that conflicts with develop
        refused = await fails(
            env, "github.create_branch", {"repo": REPO, "branch": "pulls-age-filter-2", "from": "pulls-every-open-pr"}
        )
        assert (refused.code, refused.retryable) == ("head_conflicts_with_base", False)
        message = str(refused.message)
        assert f"Conflicting files (1): {APP}." in message
        assert "github.create_branch with from develop" in message
        # the check does not know the target: a branch for another base goes to a person (ADR-2039 section 3)
        assert "when your pull request will target develop, create the branch from its current head instead" in message
        assert "when it will target another base, ask a person with human.question" in message
        assert "its pull request is free of conflicts (mergeable freshly read true)" in message
        assert "name it under Depends on and still open your pull request against develop" in message
        assert message.index("human.question") < message.index("Conflicting files")
        assert message.isascii()
        assert len(message) <= 1024
        assert "refs/heads/pulls-age-filter-2" not in refs(double)
        # the merge read contents into its scratch `op-start-<operation ID>`, which is removed when it ends
        assert any("/git/blobs/" in path for path in double.paths())
        assert scratches() == []
        # the pull request of the incident: from a branch built on it, into develop
        refused = await fails(env, "github.create_pull_request", pull("pulls-age-filter"))
        assert refused.code == "head_conflicts_with_base"
        assert f"Conflicting files (1): {APP}." in str(refused.message)
        assert "No pull request was opened" in str(refused.message)
        assert posted(double) == []
        # a head of the repository itself is compared by its commit, not by its branch name
        develop, head = refs(double)["refs/heads/develop"], refs(double)["refs/heads/pulls-age-filter"]
        journal = [path.split("?")[0] for path in double.journal()]
        assert f"GET /repos/{REPO}/compare/{develop}...{head}" in journal
        # the same work from the current develop passes: the branch at develop's head costs no merge
        before = len(double.paths())
        made = await execute(env, "github.create_branch", {"repo": REPO, "branch": "fresh", "from": "develop"})
        assert made["sha"] == refs(double)["refs/heads/develop"]
        assert not [path for path in double.paths()[before:] if "/compare/" in path]
        # the incident's own change, carried over to a branch from the current develop, opens its pull request
        opened = await execute(env, "github.create_pull_request", pull("age-from-develop"))
        assert "existing" not in opened

    run(store_dsn, double, body)


def test_work_stacked_on_a_conflict_free_pull_request_targets_the_base_branch_and_passes(
    store_dsn: str, double: GitHub
) -> None:
    """ADR-2039 section 5a: stacked only on a pull request that is free of conflicts, and the stacked pull request
    targets the base branch: the branch from the lower pull request's branch is created, and its pull request into
    `develop` opens, as the lower one's code it carries merges as well. The refused case - a branch and a pull request
    stacked on a conflicting pull request's branch - is the incident
    (`test_the_incident_is_refused_with_its_files_and_current_develop_passes`)."""

    async def body(env: Env) -> None:
        made = await execute(
            env, "github.create_branch", {"repo": REPO, "branch": "stacked-2", "from": "clean-feature"}
        )
        assert made["sha"] == refs(double)["refs/heads/clean-feature"]
        opened = await execute(env, "github.create_pull_request", pull("on-clean-feature"))
        assert "existing" not in opened

    run(store_dsn, double, body)


def test_without_the_hub_s_order_both_executors_write_as_before(store_dsn: str, double: GitHub) -> None:
    async def body(env: Env) -> None:
        start_conflicts.take({start_conflicts.FIELD: None})
        made = await execute(env, "github.create_branch", {"repo": REPO, "branch": "w", "from": "pulls-every-open-pr"})
        assert made["sha"] == refs(double)["refs/heads/pulls-every-open-pr"]
        assert "existing" not in await execute(env, "github.create_pull_request", pull("pulls-age-filter"))
        assert not [path for path in double.paths() if "/compare/" in path]

    run(store_dsn, double, body)


def test_the_order_is_taken_from_the_device_state_only_in_its_form() -> None:
    """Only `{"working_branches": [<branch name or :default>, ...]}` orders the check; no state keeps the last order,
    and anything else - absent, null, the former boolean, an empty or malformed list - orders none."""
    start_conflicts.take(None)  # no state: the last order stays
    assert start_conflicts.ordered()
    values: tuple[object, ...] = (
        None,
        True,
        "develop",
        {},
        {"working_branches": []},
        {"working_branches": "develop"},
        {"working_branches": ["develop", 1]},
        {"working_branches": ["bad..name"]},
    )
    for value in values:
        start_conflicts.take({start_conflicts.FIELD: ORDER})
        start_conflicts.take({start_conflicts.FIELD: value})
        assert not start_conflicts.ordered(), value
    start_conflicts.take({})
    assert not start_conflicts.ordered()
    start_conflicts.take({start_conflicts.FIELD: ORDER})
    start_conflicts.forget()
    assert not start_conflicts.ordered()


def test_a_clean_starting_point_other_than_develop_stays_allowed(store_dsn: str, double: GitHub) -> None:
    async def body(env: Env) -> None:
        # a commit behind develop (develop contains it): the merge base is the start itself, so no tree is read (first,
        # before another check read the trees of main and develop)
        main_sha = refs(double)["refs/heads/main"]
        before = len(double.paths())
        assert (await execute(env, "github.create_branch", {"repo": REPO, "branch": "old", "from": main_sha}))[
            "sha"
        ] == main_sha
        assert merge_reads(double.paths()[before:]) == []
        # another branch that merges cleanly (another file changed)
        await execute(env, "github.create_branch", {"repo": REPO, "branch": "from-side", "from": "side"})
        # a branch built on develop: the merge base is develop's head, so no tree is read either
        before = len(double.paths())
        await execute(env, "github.create_branch", {"repo": REPO, "branch": "on-clean", "from": "clean-feature"})
        assert merge_reads(double.paths()[before:]) == []
        assert any("/compare/" in path for path in double.paths()[before:])
        # an orphan branch without a common history with develop is no work on develop
        await execute(env, "github.create_branch", {"repo": REPO, "branch": "pages-2", "from": "gh-pages"})

    run(store_dsn, double, body)


def test_an_open_pull_request_is_still_adopted_without_a_check(store_dsn: str, double: GitHub) -> None:
    async def body(env: Env) -> None:
        found = await execute(env, "github.create_pull_request", pull("pulls-every-open-pr"))
        assert (found["number"], found["existing"]) == (1, True)
        assert not [path for path in double.paths() if "/compare/" in path]
        assert posted(double) == []

    run(store_dsn, double, body)


def test_a_pull_request_is_checked_against_the_base_it_is_given(store_dsn: str, double: GitHub) -> None:
    """A technical test: the check takes the given base, also another branch, and refuses no base by its name. No text
    of the platform recommends another pull request's branch as base (ADR-2039 section 5a)."""

    async def body(env: Env) -> None:
        # given another branch as base: clean against that base, though it conflicts with develop
        assert "existing" not in await execute(
            env, "github.create_pull_request", pull("stacked", "pulls-every-open-pr")
        )
        refused = await fails(env, "github.create_pull_request", pull("stacked"))
        assert refused.code == "head_conflicts_with_base"
        # a release pull request develop -> main merges cleanly and is not refused
        assert "existing" not in await execute(env, "github.create_pull_request", pull("develop", "main"))
        # a missing head is not_found, as GitHub's refusal of the POST
        assert (await fails(env, "github.create_pull_request", pull("nope"))).code == "not_found"

    run(store_dsn, double, body)


def test_a_repository_without_develop_is_checked_against_its_default_branch(store_dsn: str, double: GitHub) -> None:
    async def body(env: Env) -> None:
        refused = await fails(env, "github.create_branch", {"repo": SECOND, "branch": "w", "from": "old"})
        assert refused.code == "head_conflicts_with_base"
        assert "the current head of main" in str(refused.message)
        assert f"Conflicting files (1): {APP}." in str(refused.message)
        await execute(env, "github.create_branch", {"repo": SECOND, "branch": "w", "from": "main"})

    run(store_dsn, double, body)


def test_a_head_in_the_identity_s_fork_is_merged_with_the_repository_s_base(store_dsn: str, double: GitHub) -> None:
    """The base tip is read in the repository, never in the fork: the fork's own `develop` stands at `main`, against
    which `forkwork` would merge cleanly. The base's tree and contents are read in the repository, the head's in the
    fork (ADR-2039)."""
    fork_owner, fork_name = FORK.split("/")
    fork_repo = double.double.world.repo(fork_owner, fork_name)
    assert fork_repo is not None
    fork_repo.refs["refs/heads/develop"] = refs(double)["refs/heads/main"]
    develop, head = refs(double)["refs/heads/develop"], refs(double, FORK)["refs/heads/forkwork"]

    async def body(env: Env) -> None:
        def routed(branch: str) -> dict[str, Any]:
            return {"fork": {"repo": FORK, "head": f"octo-user:{branch}"}}

        refused = await fails(env, "github.create_pull_request", pull("forkwork"), data=routed("forkwork"))
        assert refused.code == "head_conflicts_with_base"
        assert f"Conflicting files (1): {APP}." in str(refused.message)
        journal = [path.split("?")[0] for path in double.journal()]
        assert f"GET /repos/{REPO}/compare/{develop}...octo-user:forkwork" in journal
        assert f"GET /repos/{REPO}/git/commits/{develop}" in journal
        assert f"GET /repos/{FORK}/git/commits/{head}" in journal
        assert f"GET /repos/{REPO}/git/commits/{head}" not in journal
        assert f"GET /repos/{FORK}/git/commits/{develop}" not in journal
        assert any(path.startswith(f"GET /repos/{FORK}/git/trees/") for path in journal)
        # the head's content of the conflicting file from the fork, the base's from the repository
        assert any(path.startswith(f"GET /repos/{FORK}/git/blobs/") for path in journal)
        assert any(path.startswith(f"GET /repos/{REPO}/git/blobs/") for path in journal)
        assert posted(double) == []
        opened = await execute(env, "github.create_pull_request", pull("forkclean"), data=routed("forkclean"))
        assert opened["fork"] == FORK

    run(store_dsn, double, body)


@pytest.mark.parametrize("name", ODD_NAMES)
def test_a_branch_name_a_path_must_encode_is_still_checked(store_dsn: str, double: GitHub, name: str) -> None:
    """A branch name with `#` or `%` built on the conflicting branch: in the identity's fork its label goes into the
    compare percent-encoded, so GitHub compares that branch and the conflict is found (unencoded, `#` cut the path, the
    compare answered `404` and the head counted as unrelated and clean). The same names in the repository itself are
    refused by both executors as well; nothing is created."""

    async def body(env: Env) -> None:
        routed = {"fork": {"repo": FORK, "head": f"octo-user:{name}"}}
        refused = await fails(env, "github.create_pull_request", pull(name), data=routed)
        assert refused.code == "head_conflicts_with_base"
        assert str(refused.message).endswith(f"Conflicting files (1): {APP}.")
        refused = await fails(env, "github.create_pull_request", pull(name))
        assert refused.code == "head_conflicts_with_base"
        refused = await fails(env, "github.create_branch", {"repo": REPO, "branch": "w", "from": name})
        assert refused.code == "head_conflicts_with_base"
        assert "refs/heads/w" not in refs(double)
        assert posted(double) == []

    run(store_dsn, double, body)


def test_a_back_merge_is_checked_like_any_other_pull_request(store_dsn: str, double: GitHub) -> None:
    """A back-merge here is a pull request with head `main` (or `staging`) into `develop` (ADR-957, ADR-902): no name
    exempts it. A clean one passes; a conflicting one is refused with its files and needs a person (`human.question`,
    ADR-2039 section 5). A technical test: a conflict-resolution branch from `develop` that merges the release branch
    with the conflicts resolved, once a person made it, passes."""

    def back(head: str) -> dict[str, Any]:
        return {**pull(head), "repo": BACK}

    async def body(env: Env) -> None:
        # (a) a back-merge that merges cleanly is opened
        assert "existing" not in await execute(env, "github.create_pull_request", back("main"))
        # (b) one that conflicts is refused with its files named; it needs a person
        refused = await fails(env, "github.create_pull_request", back("staging"))
        assert refused.code == "head_conflicts_with_base"
        message = str(refused.message)
        assert message.endswith(f"Conflicting files (1): {APP}.")
        assert "A back-merge that is refused this way needs a person: ask with human.question." in message
        assert "merge staging into" not in message
        # stacked work: only on a conflict-free pull request, named under Depends on, still against the base branch;
        # never an order to change another task's pull request, never another pull request's branch as base
        assert "name it under Depends on and still open your pull request against the base branch" in message
        assert "make that pull request free of conflicts" not in message
        assert "as its base" not in message
        assert "github.create_branch with from develop" in message
        # (c) technical: the conflict-resolution branch a person made, though develop moved on since, is opened
        assert "existing" not in await execute(env, "github.create_pull_request", back("resolve-staging"))

    run(store_dsn, double, body)


def test_an_unknown_merge_is_neither_clean_nor_a_conflict(store_dsn: str, double: GitHub) -> None:
    async def body(env: Env) -> None:
        params = {"repo": REPO, "branch": "w", "from": "pulls-every-open-pr"}
        # GitHub does not answer a read of the merge: retryable, so the pipeline retries within its bounds
        # (armed for every read: the client itself reads a failed GET again)
        compare = "GET /repos/{owner}/{repo}/compare/{basehead}"
        double.faults({"route": compare, "kind": "error", "status": 502, "times": 100})
        unanswered = await fails(env, "github.create_branch", params)
        assert (unanswered.code, unanswered.retryable) == ("mergeability_unknown", True)
        assert "counts neither as clean nor as a conflict" in str(unanswered.message)
        unanswered = await fails(env, "github.create_pull_request", pull("pulls-age-filter"))
        assert (unanswered.code, unanswered.retryable) == ("mergeability_unknown", True)
        double.double.plan.clear()
        # a tree GitHub lists only truncated: a repetition would compute the same, so not retryable
        double.faults({"route": "GET /repos/{owner}/{repo}/git/trees/{tree}", "kind": "truncated", "times": 100})
        unlisted = await fails(env, "github.create_branch", params)
        assert (unlisted.code, unlisted.retryable) == ("mergeability_unknown", False)
        assert "github.create_branch with from develop" in str(unlisted.message)
        double.double.plan.clear()
        # GitHub does not answer the read of a tip (the working branch, the base, the head): retryable as well
        start = refs(double)["refs/heads/pulls-every-open-pr"]  # a commit, so `from` itself needs no read
        double.faults(
            {"route": "GET /repos/{owner}/{repo}/git/ref/{ref}", "kind": "error", "status": 502, "times": 100}
        )
        untipped = await fails(env, "github.create_branch", {**params, "from": start})
        assert (untipped.code, untipped.retryable) == ("mergeability_unknown", True)
        assert "the current head of the working branch" in str(untipped.message)
        untipped = await fails(env, "github.create_pull_request", pull("pulls-age-filter"))
        assert (untipped.code, untipped.retryable) == ("mergeability_unknown", True)
        double.double.plan.clear()
        # nothing was created in any of them
        assert "refs/heads/w" not in refs(double)
        assert posted(double) == []

    run(store_dsn, double, body)


def test_the_refusal_names_at_most_twenty_files() -> None:
    start = start_conflicts.Start(REPO, "develop", "a" * 40, "b" * 40, "topic", REPO, "b" * 40)
    paths = [f"src/f{number:02}.py" for number in range(25)]
    failed = start_conflicts.pull_refused(start, paths)
    assert isinstance(failed, OperationFailed)
    message = str(failed.message)
    assert "Conflicting files (25): src/f00.py, " in message
    assert "src/f19.py and 5 more." in message
    assert "src/f20.py" not in message


def test_an_older_guest_reads_the_codes_as_codes_it_knows() -> None:
    """A guest without the change `ADR-2039` refuses an answer its contracts do not allow: it reads the codes as
    `conflicts_unresolved` and `upstream_error`, with the same message, in every answer and list."""
    assert {start_conflicts.CONFLICTS, start_conflicts.UNKNOWN} <= OPERATION_ERROR_CODES
    for code, older in (
        ("head_conflicts_with_base", "conflicts_unresolved"),
        ("mergeability_unknown", "upstream_error"),
    ):
        answer = {"operation_id": "o", "status": "failed", "error": {"code": code, "message": "m"}}
        assert guest_features.without_start_codes(answer)["error"] == {"code": older, "message": "m"}
        assert guest_features.code_for(code, forks=True, moves=True, starts=False) == older
        assert guest_features.code_for(code, forks=True, moves=True) == code
    assert guest_features.without_start_codes({"status": "ok"}) == {"status": "ok"}
    assert (guest_features.STARTS, guest_features.without_start_codes) in guest_features.older_forms()
    assert guest_features.STARTS.name == "ADR-2039"


def test_a_rate_limit_stays_on_the_quota_hold(store_dsn: str, double: GitHub) -> None:
    """ADR-2039 section 4 (b): a rate limit of a read of the merge is no `mergeability_unknown` - the executor answers
    GitHub's failure as every GitHub executor does (`upstream_error`, retryable, which the pipeline holds for the
    account's quota and then retries); it counts neither as clean nor as a conflict, and nothing is created."""

    async def body(env: Env) -> None:
        compare = "GET /repos/{owner}/{repo}/compare/{basehead}"
        double.faults({"route": compare, "kind": "primary_rate_limit", "times": 100})
        params = {"repo": REPO, "branch": "w", "from": "pulls-every-open-pr"}
        limited = await fails(env, "github.create_branch", params)
        assert (limited.code, limited.retryable) == ("upstream_error", True)
        assert "refs/heads/w" not in refs(double)
        assert posted(double) == []

    run(store_dsn, double, body)


def test_reading_passes_on_a_rate_limit_and_every_other_refusal() -> None:
    """`reading` maps only a read GitHub did not answer; a rate limit and a refusal pass on unchanged."""

    async def through(error: GitHubError) -> Exception:
        try:
            async with start_conflicts.reading("topic", "develop"):
                raise error
        except (GitHubError, OperationFailed) as found:
            return found
        raise AssertionError("reading swallowed the error")

    limited = GitHubError("rate_limited", status=403, retryable=True, retry_after=60.0)
    assert asyncio.run(through(limited)) is limited
    refused = GitHubError("forbidden", status=403)
    assert asyncio.run(through(refused)) is refused
    unanswered = asyncio.run(through(GitHubError("server_error", status=502, retryable=True)))
    assert isinstance(unanswered, OperationFailed)
    assert (unanswered.code, unanswered.retryable) == ("mergeability_unknown", True)


class Answers:
    """A client of canned answers by path: an exception is raised, anything else is the answer's data."""

    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers = answers

    async def request(self, _method: str, path: str, **_kw: Any) -> Any:
        found = self.answers[path]
        if isinstance(found, BaseException):
            raise found
        return SimpleNamespace(data=found)


def test_a_working_branch_that_cannot_be_read_is_an_invalid_answer() -> None:
    """Without `develop`, a default branch that is no branch name, or one without a head, is an invalid answer of
    GitHub (`upstream_error` of the executor), never a working branch of the device's own choice."""
    repo = "o/r"
    develop = f"/repos/{repo}/git/ref/heads/develop"
    missing = GitHubError("not_found", status=404)
    for answers in (
        {develop: missing, f"/repos/{repo}": {"default_branch": ""}},
        {develop: missing, f"/repos/{repo}": {}},
        {
            develop: missing,
            f"/repos/{repo}": {"default_branch": "trunk"},
            f"/repos/{repo}/git/ref/heads/trunk": missing,
        },
    ):
        with pytest.raises(GitHubError) as caught:
            asyncio.run(start_conflicts.working_branch(Answers(answers), repo, ORDER_NAMES))  # type: ignore[arg-type]
        assert caught.value.kind == "invalid_response"
    found = {develop: missing, f"/repos/{repo}": {"default_branch": "trunk"}}
    found[f"/repos/{repo}/git/ref/heads/trunk"] = {"object": {"sha": "c" * 40}}
    named = asyncio.run(start_conflicts.working_branch(Answers(found), repo, ORDER_NAMES))  # type: ignore[arg-type]
    assert named == ("trunk", "c" * 40)


def test_the_working_branch_is_the_first_of_the_hub_s_order_that_exists() -> None:
    """E-76: the runner takes the working branches in the hub's order and adds none of its own - the first name that
    exists counts, `:default` the default branch; an order without `:default` whose names are all missing is
    `not_found`, never a branch of the device's choice."""
    repo = "o/r"
    missing = GitHubError("not_found", status=404)
    answers = {
        f"/repos/{repo}/git/ref/heads/main-line": missing,
        f"/repos/{repo}/git/ref/heads/trunk": {"object": {"sha": "d" * 40}},
        f"/repos/{repo}/git/ref/heads/develop": {"object": {"sha": "e" * 40}},
    }
    names = ("main-line", "trunk", "develop")
    assert asyncio.run(start_conflicts.working_branch(Answers(answers), repo, names)) == ("trunk", "d" * 40)  # type: ignore[arg-type]
    with pytest.raises(OperationFailed) as caught:
        asyncio.run(start_conflicts.working_branch(Answers(answers), repo, ("main-line",)))  # type: ignore[arg-type]
    assert caught.value.code == "not_found"
    assert "None of the working branches the platform names (main-line) exists in o/r" in str(caught.value.message)


def test_the_double_compares_across_its_fork_network_and_seeds_merge_commits(
    start_github: Callable[..., GitHub],
) -> None:
    """The GitHub double compares a head named `<owner>:<ref>` - of the repository's own owner, or of an account's
    fork, 404 for an account without one - and refuses to seed a merge of a branch it does not know."""
    github = start_github(world=world())
    headers = {"Authorization": f"Bearer {TOKEN}", "Accept": "application/vnd.github+json"}

    def compare(basehead: str) -> int:
        return httpx.get(f"{github.url}/repos/{REPO}/compare/{basehead}", headers=headers, timeout=10).status_code

    assert compare("main...octo-org:develop") == 200
    assert compare("main...octo-user:forkwork") == 200
    assert compare("main...nobody:develop") == 404
    broken = world()
    broken["repositories"][2]["branches"][4]["commits"][0]["merge"] = "no-such-branch"
    with pytest.raises(SeedError, match="cannot merge"):
        start_github(world=broken)


def test_a_head_at_the_base_tip_needs_no_merge(store_dsn: str, double: GitHub) -> None:
    """A head that is the base tip merges without conflicts and costs no compare; GitHub itself then refuses the pull
    request without commits, as before (`upstream_error`)."""

    async def body(env: Env) -> None:
        failed = await fails(env, "github.create_pull_request", pull("at-develop"))
        assert failed.code == "upstream_error"
        assert not [path for path in double.paths() if "/compare/" in path]
        assert posted(double) == [f"POST /repos/{REPO}/pulls"]

    run(store_dsn, double, body)


def test_a_merge_larger_than_the_platform_computes_is_not_retried(
    store_dsn: str, double: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-2039 section 4 (a): more file contents than `merge_base.MAX_BLOB_READS` is `mergeability_unknown`, not
    retryable, with the way out named; nothing is created."""
    monkeypatch.setattr(merge_base, "MAX_BLOB_READS", 0)

    async def body(env: Env) -> None:
        params = {"repo": REPO, "branch": "w", "from": "pulls-every-open-pr"}
        large = await fails(env, "github.create_branch", params)
        assert (large.code, large.retryable) == ("mergeability_unknown", False)
        message = str(large.message)
        assert "The platform does not retry it" in message
        assert "request it again later, or, when your pull request will target develop, create the branch" in message
        assert "github.create_branch with from develop), which needs no merge check" in message
        assert "when it will target another base, ask a person with human.question" in message
        assert "make the change smaller, or resolve the merge with develop locally and push it" in message
        assert "always passes" not in message
        assert len(message) <= 1024
        large = await fails(env, "github.create_pull_request", pull("pulls-age-filter"))
        assert (large.code, large.retryable) == ("mergeability_unknown", False)
        message = str(large.message)
        assert "request it again later, or start a new branch from the current head of develop" in message
        assert "which needs no merge check" in message
        assert "human.question" not in message
        assert "always passes" not in message
        assert "refs/heads/w" not in refs(double)
        assert posted(double) == []

    run(store_dsn, double, body)


def test_a_base_archive_the_check_takes_is_recorded_for_the_task(
    store_dsn: str, start_github: Callable[..., GitHub], tmp_path: Path
) -> None:
    """ADR-776 section 3: more contents changed on both sides than `merge_base.BLOB_READS_CHEAP` come from the base's
    archive, and the check names the task, so the archive's use is recorded for the task's wipe. The double answers
    under its bound address, so the tarball's redirect stays on it."""
    double = start_github(public=None, world=world())
    SCRATCH[0] = tmp_path / "tmp"

    async def body(env: Env) -> None:
        params = {"repo": MANY, "branch": "w", "from": "wide"}
        session = SimpleNamespace(owner_id=ALICE, id=uuid7(), task_id=TASK)
        ctx = replace(context_for(env, params), session=session)  # type: ignore[arg-type]
        created = await EXECUTORS["github.create_branch"](ctx)
        assert created["branch"] == "w"
        assert any("/tarball/" in path for path in double.paths())
        used = await env.rows("SELECT task_id::text FROM runner.github_archive_use")
        assert used == [(TASK,)]
        # the clean merge read contents into its scratch, which is removed when it ends
        assert scratches() == []

    run(store_dsn, double, body)


def test_a_base_archive_larger_than_the_platform_reads_is_unknown(
    store_dsn: str, start_github: Callable[..., GitHub], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ADR-2039 section 4 (a): an archive of the base larger than `archives.ARCHIVE_LIMIT` is `mergeability_unknown`,
    not retryable, for both executors; nothing is created."""
    double = start_github(public=None, world=world())
    SCRATCH[0] = tmp_path / "tmp"
    monkeypatch.setattr(archives, "ARCHIVE_LIMIT", 1)

    async def body(env: Env) -> None:
        large = await fails(env, "github.create_branch", {"repo": MANY, "branch": "w", "from": "wide"})
        assert (large.code, large.retryable) == ("mergeability_unknown", False)
        assert "a larger archive of the base than the platform reads" in str(large.message)
        large = await fails(env, "github.create_pull_request", {**pull("wide"), "repo": MANY})
        assert (large.code, large.retryable) == ("mergeability_unknown", False)
        assert "refs/heads/w" not in refs(double, MANY)
        assert posted(double) == []

    run(store_dsn, double, body)


@pytest.mark.parametrize("limits", [{"max_entries": 1}, {"max_bytes": 1}])
def test_archive_content_over_the_limits_is_unknown(
    store_dsn: str,
    start_github: Callable[..., GitHub],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    limits: dict[str, int],
) -> None:
    """ADR-2039 section 4 (a): content or entries of the base's archive over `archives.CONTENT_LIMITS` -
    `tarsafe.UnsafeArchive("size_exceeded")` - is a merge larger than the platform reads: `mergeability_unknown`, not
    retryable, with the way out, for both executors; nothing is created."""
    double = start_github(public=None, world=world())
    SCRATCH[0] = tmp_path / "tmp"
    current = archives.CONTENT_LIMITS
    monkeypatch.setattr(
        archives,
        "CONTENT_LIMITS",
        tarsafe.Limits(
            max_bytes=limits.get("max_bytes", current.max_bytes),
            max_entries=limits.get("max_entries", current.max_entries),
        ),
    )

    async def body(env: Env) -> None:
        large = await fails(env, "github.create_branch", {"repo": MANY, "branch": "w", "from": "wide"})
        assert (large.code, large.retryable) == ("mergeability_unknown", False)
        assert "github.create_branch with from develop), which needs no merge check" in str(large.message)
        large = await fails(env, "github.create_pull_request", {**pull("wide"), "repo": MANY})
        assert (large.code, large.retryable) == ("mergeability_unknown", False)
        assert "start a new branch from the current head of develop" in str(large.message)
        assert "refs/heads/w" not in refs(double, MANY)
        assert posted(double) == []

    run(store_dsn, double, body)


@pytest.mark.parametrize(("refusal", "code"), [("archive_invalid", "upstream_error"), ("path_invalid", "path_invalid")])
def test_a_refused_archive_ends_as_github_merge_base_ends_it(
    store_dsn: str, double: GitHub, monkeypatch: pytest.MonkeyPatch, refusal: str, code: str
) -> None:
    """An archive refused as unsafe (`tarsafe.UnsafeArchive`) other than for its size ends as `github.merge_base`
    answers it: `upstream_error` for an invalid archive, the refusal's own code for an invalid path, with a message;
    nothing is created."""

    async def refused(*_args: Any, **_kwargs: Any) -> Path:
        raise tarsafe.UnsafeArchive(refusal)  # type: ignore[arg-type]

    monkeypatch.setattr(merge_base, "_archive", refused)

    async def body(env: Env) -> None:
        failed = await fails(env, "github.create_branch", {"repo": MANY, "branch": "w", "from": "wide"})
        assert (failed.code, failed.message) == (code, start_conflicts.ARCHIVE_REFUSED)
        assert "refs/heads/w" not in refs(double, MANY)

    run(store_dsn, double, body)


def test_the_way_out_survives_the_cut_with_the_longest_branch_names() -> None:
    """Module docstring, "Refused": echoed branch names are capped (`start_conflicts.NAME_MAX`), so with names of the
    longest length a branch may have every message still names the way out before the cut of `failures.MESSAGE_MAX`."""
    name = "b" * BRANCH_MAX
    cut = MESSAGE_MAX - len("...")
    for branch in (True, False):
        start = start_conflicts.Start(REPO, name, "a" * 40, "c" * 40, name, REPO, "c" * 40, for_branch=branch)
        with pytest.raises(OperationFailed) as unjudged:
            start_conflicts._judged(start, {"a.py": "binary"})
        assert str(unjudged.value.message).index("Files it cannot judge") < cut
        unknown = start_conflicts.unknown(name, name, retryable=False, branch=branch)
        assert len(str(unknown.message)) <= cut
    start = start_conflicts.Start(REPO, name, "a" * 40, "c" * 40, name, REPO, "c" * 40)
    assert str(start_conflicts.branch_refused(start, name, [APP]).message).index("Conflicting files") < cut
    assert str(start_conflicts.pull_refused(start, [APP]).message).index("Conflicting files") < cut
    assert "b" * (start_conflicts.NAME_MAX + 1) not in str(start_conflicts.pull_refused(start, [APP]).message)


def test_a_conflict_the_platform_cannot_judge_like_git_is_unknown(store_dsn: str, double: GitHub) -> None:
    """ADR-2039 section 2: develop renamed `a.py`, the head changed it - git merges that through rename detection, the
    platform's merge sees a deletion against a change (`modify_delete`). With only such conflicts the answer is a
    `mergeability_unknown` that names the files after the way out, never `head_conflicts_with_base`."""

    async def body(env: Env) -> None:
        unknown = await fails(env, "github.create_pull_request", {**pull("edit-renamed"), "repo": RENAMES})
        assert (unknown.code, unknown.retryable) == ("mergeability_unknown", False)
        message = str(unknown.message)
        assert "a deletion against a change may be a rename" in message
        assert "github.create_branch with from develop" in message
        assert message.index("which needs no merge check") < message.index("Files it cannot judge (1): a.py.")
        assert len(message) <= 1024
        params = {"repo": RENAMES, "branch": "w", "from": "edit-renamed"}
        unknown = await fails(env, "github.create_branch", params)
        assert (unknown.code, unknown.retryable) == ("mergeability_unknown", False)
        message = str(unknown.message)
        assert message.index("ask a person with human.question") < message.index("Files it cannot judge (1): a.py.")
        assert "refs/heads/w" not in refs(double, RENAMES)
        assert posted(double) == []

    run(store_dsn, double, body)


def test_a_protected_name_is_judged_by_its_sides(store_dsn: str, double: GitHub) -> None:
    """ADR-2039 section 2: `protected` is no kind of its own. develop renamed AGENTS.md and the head changed it - git
    merges that, the platform's merge sees a deletion against a change: `mergeability_unknown`, not retryable, for both
    executors. A binary protected file changed on both sides is `binary` as well. A protected text line conflict is
    still refused."""

    async def body(env: Env) -> None:
        unknown = await fails(env, "github.create_pull_request", {**pull("edit-agents"), "repo": RENAMES})
        assert (unknown.code, unknown.retryable) == ("mergeability_unknown", False)
        assert str(unknown.message).endswith("Files it cannot judge (1): AGENTS.md.")
        unknown = await fails(env, "github.create_branch", {"repo": RENAMES, "branch": "w", "from": "edit-agents"})
        assert (unknown.code, unknown.retryable) == ("mergeability_unknown", False)
        unknown = await fails(env, "github.create_pull_request", {**pull("protected-binary"), "repo": RENAMES})
        assert (unknown.code, unknown.retryable) == ("mergeability_unknown", False)
        assert str(unknown.message).endswith("Files it cannot judge (1): .gitconfig.")
        refused = await fails(env, "github.create_pull_request", {**pull("protected-line"), "repo": RENAMES})
        assert refused.code == "head_conflicts_with_base"
        assert str(refused.message).endswith("Conflicting files (1): .mcp.json.")
        assert "refs/heads/w" not in refs(double, RENAMES)
        assert posted(double) == []

    run(store_dsn, double, body)


def test_a_line_conflict_only_of_untrusted_regions_is_unknown(store_dsn: str, double: GitHub) -> None:
    """ADR-2039 section 2: `content` is not always git's verdict. Changes one blank line, one closing brace or repeated
    blank lines apart conflict in the platform's line merge although git merges them cleanly: each such file is
    `ambiguous`, and with only such files the answer is `mergeability_unknown`, not retryable, for both executors. A
    change of the same line is still refused."""

    async def body(env: Env) -> None:
        unknown = await fails(env, "github.create_pull_request", {**pull("untrusted"), "repo": LINES})
        assert (unknown.code, unknown.retryable) == ("mergeability_unknown", False)
        assert str(unknown.message).endswith("Files it cannot judge (3): one.py, three.py, two.py.")
        unknown = await fails(env, "github.create_branch", {"repo": LINES, "branch": "w", "from": "untrusted"})
        assert (unknown.code, unknown.retryable) == ("mergeability_unknown", False)
        refused = await fails(env, "github.create_pull_request", {**pull("overlap"), "repo": LINES})
        assert refused.code == "head_conflicts_with_base"
        assert str(refused.message).endswith("Conflicting files (1): one.py.")
        assert "refs/heads/w" not in refs(double, LINES)
        assert posted(double) == []

    run(store_dsn, double, body)


def test_a_repeated_create_branch_answers_the_branch_its_first_attempt_made(store_dsn: str, double: GitHub) -> None:
    """A lost answer: attempt 1 created the branch from a conflicting start (the check was off then, or the answer was
    lost after the write); a repeated attempt finds the branch at the resolved commit and answers it before the check,
    so no refusal says that nothing was created. A repeated attempt without such a branch, or whose branch exists at
    another commit, is checked as before; a clean start then fails `branch_exists`. Attempt 1 never takes a branch it
    finds for its own (`ctx.attempt > 1`): at the resolved commit as well, it is `branch_exists`."""

    async def body(env: Env) -> None:
        params = {"repo": REPO, "branch": "w", "from": "pulls-every-open-pr"}
        start_conflicts.forget()
        first = await execute(env, "github.create_branch", params)
        start_conflicts.take({start_conflicts.FIELD: ORDER})
        again = await execute(env, "github.create_branch", params, attempt=2)
        assert again == first
        refused = await fails(env, "github.create_branch", {**params, "branch": "w2"}, attempt=2)
        assert refused.code == "head_conflicts_with_base"
        assert "refs/heads/w2" not in refs(double)
        # the branch exists at another commit: no earlier attempt made it, so the check runs
        before = refs(double)
        refused = await fails(env, "github.create_branch", {**params, "branch": "side"}, attempt=2)
        assert refused.code == "head_conflicts_with_base"
        exists = await fails(env, "github.create_branch", {**params, "branch": "side", "from": "develop"}, attempt=2)
        assert (exists.code, exists.retryable) == ("branch_exists", False)
        # attempt 1 on a branch that exists at exactly the resolved (clean) commit: no lost answer, `branch_exists`
        exists = await fails(env, "github.create_branch", {**params, "branch": "side", "from": "side"})
        assert (exists.code, exists.retryable) == ("branch_exists", False)
        assert refs(double) == before

    run(store_dsn, double, body)


def test_a_repeated_create_branch_finds_the_branch_in_the_identity_s_fork(
    store_dsn: str, double: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The same for a branch the pre-check routed to the identity's fork: the fork it named, and - when the pre-check
    found no fork and attempt 1 created it (`create`) - the fork as it is now, looked up read only (`fork.find`). No
    fork, or a lookup that fails, leaves the check to run as before. The fork holds the repository's branches, also the
    conflicting `pulls-every-open-pr`, which stands for the branch attempt 1 created there."""
    params = {"repo": REPO, "branch": "pulls-every-open-pr", "from": "pulls-every-open-pr"}
    sha = refs(double)["refs/heads/pulls-every-open-pr"]
    named = {"repo": FORK, "owner": "octo-user", "create": False, "html_url": None, "rights": "pull"}
    created = {"repo": None, "owner": "octo-user", "create": True, "html_url": None, "rights": "pull"}
    none = {**created, "owner": "octo-other"}

    async def body(env: Env) -> None:
        for routed in (named, created):
            before = len(double.paths())
            found = await execute(env, "github.create_branch", params, data={"fork": routed}, attempt=2)
            assert found == {"branch": "pulls-every-open-pr", "sha": sha, "fork": FORK}
            # the fork the pre-check named is taken as it is: no lookup of the fork (`fork.find`: the repository of
            # the same name, then the list of forks)
            reads = [path.split("?")[0] for path in double.paths()[before:]]
            looked_up = [path for path in reads if path == f"GET /repos/{FORK}" or path.endswith("/forks")]
            assert bool(looked_up) == (routed is created), looked_up
        refused = await fails(env, "github.create_branch", params, data={"fork": none}, attempt=2)
        assert refused.code == "head_conflicts_with_base"

        async def lookup_fails(*_args: Any) -> None:
            raise fork_module.LookupFailed("GET /repos/octo-org/hello/forks", GitHubError("server_error", status=502))

        monkeypatch.setattr(fork_module, "find", lookup_fails)
        refused = await fails(env, "github.create_branch", params, data={"fork": created}, attempt=2)
        assert refused.code == "head_conflicts_with_base"
        assert posted(double) == []

    run(store_dsn, double, body)


def test_a_line_conflict_next_to_a_binary_one_is_refused(store_dsn: str, double: GitHub) -> None:
    """ADR-2039 section 2: one conflict the platform judges like git (`content`) refuses the start; the binary file
    that conflicts as well is named with its kind."""

    async def body(env: Env) -> None:
        refused = await fails(env, "github.create_pull_request", {**pull("binary-and-line"), "repo": RENAMES})
        assert refused.code == "head_conflicts_with_base"
        assert str(refused.message).endswith("Conflicting files (2): app.txt, data.bin (binary).")
        assert posted(double) == []

    run(store_dsn, double, body)


@pytest.mark.parametrize(
    ("head", "code", "named"),
    [
        ("p-link", "head_conflicts_with_base", "Conflicting files (1): CLAUDE.md."),
        ("p-ancestor", "head_conflicts_with_base", "Conflicting files (1): .mcp.json."),
        ("p-deleted", "mergeability_unknown", "Files it cannot judge (1): AGENTS.md."),
        ("p-large", "mergeability_unknown", "Files it cannot judge (1): .gitconfig."),
        ("p-added", "head_conflicts_with_base", "Conflicting files (1): claude.local.md."),
        ("added-both", "head_conflicts_with_base", "Conflicting files (1): new.txt."),
        ("p-typed", "head_conflicts_with_base", "Conflicting files (1): typed.md."),
        ("p-link-gone", "head_conflicts_with_base", "Conflicting files (1): gone.md."),
    ],
)
def test_every_shape_of_a_protected_conflict_is_judged_by_its_sides(
    store_dsn: str, double: GitHub, head: str, code: str, named: str
) -> None:
    """ADR-2039 section 2 (`_reclassified`): a link changed on both sides and a regular file against a deleted link (an
    ancestor that is no regular file) stay `protected` and refuse; a protected name deleted on the head and changed on
    the base is `modify_delete`, one whose base version is over `merge3.TEXT_LIMIT` is `binary` - both unknown, not
    retryable. Added on both sides with different lines (no ancestor), a protected and an ordinary file refuse. A file
    both sides hold, one as a link, and a file the base deleted that the head made a link stay `protected`: refused."""

    async def body(env: Env) -> None:
        failed = await fails(env, "github.create_pull_request", {**pull(head), "repo": PROTECT})
        assert (failed.code, failed.retryable) == (code, False)
        assert str(failed.message).endswith(named)
        assert posted(double) == []

    run(store_dsn, double, body)


def test_a_pull_request_into_a_missing_base_is_not_found(store_dsn: str, double: GitHub) -> None:
    """A base that does not exist is `not_found` with GitHub's own words for the `POST`, before any merge and without
    the `POST`."""

    async def body(env: Env) -> None:
        missing = await fails(env, "github.create_pull_request", pull("clean-feature", base="no-such-base"))
        assert (missing.code, missing.message) == ("not_found", "The head or base branch does not exist.")
        assert posted(double) == []

    run(store_dsn, double, body)


def test_the_order_is_read_once_per_create_branch(
    store_dsn: str, double: GitHub, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A device state without the order that arrives while `github.create_branch` runs changes nothing for this
    attempt: it checks against the working branches it read at its start and names them, never an empty list."""
    resolved = branches_module.resolve

    async def resolve_then_forget(*args: Any) -> str:
        found = await resolved(*args)
        start_conflicts.forget()  # the next device state names no order
        return found

    monkeypatch.setattr(branches_module, "resolve", resolve_then_forget)

    async def body(env: Env) -> None:
        refused = await fails(env, "github.create_branch", {"repo": REPO, "branch": "w", "from": "pulls-every-open-pr"})
        assert refused.code == "head_conflicts_with_base"
        assert "current head of develop" in str(refused.message)
        assert "refs/heads/w" not in refs(double)

    run(store_dsn, double, body)
