"""U-RUN-github: what each operation that moves Git data costs of the REST quota (ADR-370 addendum of 2026-12-26, "Git
data travels over the Git protocol", whose table these figures are). One task's usual work - a checkout, a merge of the
base into a pull request, a commit with a binary file, its push, a new branch, a rebase, a bundle - runs twice against
the GitHub double, each time in a daemon that knows nothing yet: once with the Git protocol and once without it, which
is the way over REST every operation took before."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from agent_runner.github import client as github_client

from .conftest import REPO
from .run10_kit import R10, no_git, rest, run10, world
from .test_merge_base import advance, root_of
from .test_rebase_pipeline import FORK, READER, reader_world

UNCOUNTED = re.compile(r"GET /(user|repos/[^/]+/[^/]+|codeload/.*)")
"""What is no request for Git data: the account and the repository themselves - whether the identity may read and write
it, kept for minutes for all operations - and the download a counted answer leads to."""
FILES = [f"src/m{number}.py" for number in range(6)]
"""Files both sides of the merge change, each in lines of its own."""
Costs = Callable[[str, Callable[..., Any], Path], dict[str, list[str]]]
LINES = [f"line {number}\n" for number in range(9)]


def text(path: str, **changed: str) -> str:
    """The content of `path`, which no other file has."""
    return f"# {path}\n" + "".join(changed.get(f"at{number}", line) for number, line in enumerate(LINES))


class Counted:
    """The requests of each operation GitHub counts (`UNCOUNTED`: but those)."""

    def __init__(self, r: R10, sid: str) -> None:
        self.r, self.sid = r, sid
        self.found: dict[str, list[str]] = {}

    async def run(self, op_type: str, params: dict[str, Any], *, fresh: bool = True) -> dict[str, Any]:
        """Run an operation, in a daemon that kept nothing before it when `fresh`."""
        if fresh:
            github_client.settings_for(self.r.ok.env.context).cache.clear()
        start = len(self.r.journal())
        op = await self.r.run(self.sid, op_type, {"repo": REPO, **params})
        assert op.state == "succeeded" or op_type == "github.bundle", (op_type, op.answer)
        self.found[op_type] = [line for line in rest(self.r.journal()[start:]) if not UNCOUNTED.fullmatch(line)]
        return op.result or {}


async def usual_work(r: R10) -> dict[str, list[str]]:
    """One task's work on a repository it may push to."""
    counted = Counted(r, await r.session())
    run = counted.run
    await run("github.checkout", {"ref": "main"})
    await run("github.merge_base", {"number": 1})
    await run("github.checkout", {"ref": "main"})
    root = root_of(r, counted.sid)
    (root / "README.md").write_text("changed\n")
    (root / "image.bin").write_bytes(bytes(range(256)))
    made = await run("github.commit", {"branch": "work", "message": "Change."})
    await run("github.push", {"branch": "work", "commit_sha": made["commit_sha"]}, fresh=False)
    await run("github.create_branch", {"branch": "copy", "from": "work"})
    await run("github.bundle", {"ref": "main", "base": "feature"})
    return counted.found


async def rebase_work(r: R10, github: Any) -> dict[str, list[str]]:
    """The rebase of three commits of a fork's branch, each with a file the upstream changed as well."""
    counted = Counted(r, await r.session())
    run = counted.run
    await run("github.checkout", {"ref": "main"})
    for number in range(3):
        github.clock.now += 60  # GitHub's comparison lists the commits by their time
        (root_of(r, counted.sid) / FILES[number]).write_text(text(FILES[number], at0="mine\n"))
        made = await run("github.commit", {"branch": "work", "message": f"Change {number}."}, fresh=False)
        await run("github.push", {"branch": "work", "commit_sha": made["commit_sha"]}, fresh=False)
    advance(github, "main", {path: text(path, at8="theirs\n") for path in FILES})
    await run("github.rebase", {"repo": FORK, "branch": "work", "onto": "main"})
    return {"github.rebase": counted.found["github.rebase"]}


def usual_costs(dsn: str, start_github: Callable[..., Any], tmp_path: Path) -> dict[str, list[str]]:
    data = world()
    data["repositories"][0]["branches"][1]["commits"][0]["files"].update(
        {path: text(path, at0="mine\n") for path in FILES}
    )
    data["repositories"][0]["branches"][0]["commits"][0]["files"].update({path: text(path) for path in FILES})
    github = start_github(world=data)
    advance(github, "main", {path: text(path, at8="theirs\n") for path in FILES})
    seen: dict[str, list[str]] = {}

    async def body(r: R10) -> None:
        seen.update(await usual_work(r))

    run10(dsn, github, tmp_path, body)
    return seen


def rebase_costs(dsn: str, start_github: Callable[..., Any], tmp_path: Path) -> dict[str, list[str]]:
    data = reader_world()
    data["repositories"][0]["branches"][0]["commits"][0]["files"].update({path: text(path) for path in FILES})
    github = start_github(world=data)
    seen: dict[str, list[str]] = {}

    async def body(r: R10) -> None:
        seen.update(await rebase_work(r, github))

    run10(dsn, github, tmp_path, body, allowed=(REPO, FORK), token=READER)
    return seen


PULL = f"GET /repos/{REPO}/pulls/1"
BOUNDS = {
    "github.checkout": [],
    "github.merge_base": [PULL],
    "github.commit": [f"POST /repos/{REPO}/git/commits"],
    "github.push": [],
    "github.create_branch": [],
    "github.bundle": [],
    "github.rebase": [f"POST /repos/{FORK}/git/commits"] * 3,
}
"""What each operation costs with the Git protocol: the pull request is no Git data, and a commit is signed, or its
signature taken, only by the request that makes it."""
BEFORE = {
    "github.checkout": 2,
    "github.merge_base": 19,
    "github.commit": 5,
    "github.push": 3,
    "github.create_branch": 2,
    "github.bundle": 2,
    "github.rebase": 26,
}
"""How many it costs without it. The push's third is the boundary walk of the merge owner's head proof (ADR-695
addendum of 2026-12-29): without the Git protocol it compares the default branch with the head (`push._compare`)."""


@pytest.mark.parametrize("work", [usual_costs, rebase_costs])
def test_the_git_protocol_leaves_one_counted_request_per_commit(
    store_dsn: str, start_github: Callable[..., Any], tmp_path: Path, work: Costs
) -> None:
    seen = work(store_dsn, start_github, tmp_path)
    assert seen == {op_type: BOUNDS[op_type] for op_type in seen}


@pytest.mark.parametrize("work", [usual_costs, rebase_costs])
def test_the_same_work_without_the_git_protocol(
    store_dsn: str, start_github: Callable[..., Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, work: Costs
) -> None:
    """The way back is whole: every operation ends the same over REST, but for the bundle, which is a pack itself."""
    no_git(monkeypatch)
    seen = work(store_dsn, start_github, tmp_path)
    assert {op_type: len(sent) for op_type, sent in seen.items()} == {op_type: BEFORE[op_type] for op_type in seen}
