"""U-HUB-coordinator base merge (ADR-1469; `agent_hub.coordinator.basemerge`): the files both sides of a conflicting
head changed since the merge base, read with the hub's read-only App (GitHub mocked), kept with the facts of the head
and taken by the coordinator - without a database."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from agent_hub.automerge import hubfacts
from agent_hub.coordinator import basemerge
from agent_hub.features import Switches
from agent_hub.pulls.github_app import GitHubAppError

REPO = "invented-org/invented-core"
HEAD = "c" * 40


class Read:
    """GitHub's answers by path; an exception is raised."""

    def __init__(self, answers: dict[str, Any]) -> None:
        self.answers = answers
        self.paths: list[str] = []

    async def get(self, path: str, params: Any = None) -> Any:
        self.paths.append(path)
        found = self.answers[path]
        if isinstance(found, Exception):
            raise found
        return found


OURS = f"/repos/{REPO}/compare/release/next...{HEAD}"
THEIRS = f"/repos/{REPO}/compare/{HEAD}...release/next"


def files(*names: Any) -> dict[str, Any]:
    return {"files": [name if isinstance(name, dict) else {"filename": name, "status": "modified"} for name in names]}


def run(read: Read) -> dict[str, Any] | None:
    return asyncio.run(basemerge.overlap(read, REPO, HEAD, "release/next"))


def test_the_files_both_sides_changed_with_the_old_path_of_a_rename() -> None:
    renamed = {"filename": "src/new.py", "previous_filename": "src/old.py"}
    read = Read({OURS: files("b.py", renamed, "z.md"), THEIRS: files("src/old.py", "b.py", "c.py")})
    assert run(read) == {"paths": ["b.py", "src/old.py"], "total": 2}
    assert read.paths == [OURS, THEIRS]  # the base branch's name stays a path with its slash
    assert run(Read({OURS: files("a.py"), THEIRS: files("b.py")})) == {"paths": [], "total": 0}


def test_at_most_kept_paths_and_the_count_of_all() -> None:
    names = [f"f{index:03}.py" for index in range(150)]
    found = run(Read({OURS: files(*names), THEIRS: files(*names)}))
    assert found is not None
    paths = found["paths"]
    assert (len(paths), paths[0], paths[-1], found["total"]) == (100, "f000.py", "f099.py", 150)


@pytest.mark.parametrize(
    "answer",
    [
        files(*[f"f{index}" for index in range(basemerge.COMPARE_FILES)]),  # GitHub may have cut the list
        {"files": "none"},
        [],
        files({"filename": 7}),
        files("ok", "bad-entry-below", {"status": "added"}),
        files("ok", {"filename": "new.py", "status": "renamed"}),
        files("ok", {"filename": "new.py"}),
        files("ok", {"filename": "new.py", "status": None, "previous_filename": ""}),
    ],
    ids=[
        *("cut", "not-a-list", "not-an-object", "name-not-text", "entry-without-name", "rename-without-old-name"),
        *("no-status-and-no-old-name", "no-status-and-an-empty-old-name"),
    ],
)
def test_a_list_that_may_be_cut_or_is_out_of_form_is_unknown(answer: Any) -> None:
    assert run(Read({OURS: files("a.py"), THEIRS: answer})) is None
    assert run(Read({OURS: answer, THEIRS: files("a.py")})) is None


def test_a_read_that_fails_is_unknown_and_the_budget_is_raised() -> None:
    assert run(Read({OURS: GitHubAppError("not_found", 404), THEIRS: files("a.py")})) is None
    assert run(Read({OURS: files("a.py"), THEIRS: GitHubAppError("invalid_answer")})) is None
    with pytest.raises(GitHubAppError, match="rate_limited"):
        run(Read({OURS: GitHubAppError("rate_limited", 403), THEIRS: files("a.py")}))


def test_the_build_keeps_the_list_beside_auto_merge_s_facts() -> None:
    built = hubfacts.Built(HEAD, "release/next", {"checks": "success"}, hubfacts.Checked(True))
    read = Read({OURS: files("a.py"), THEIRS: files("a.py")})
    kept = asyncio.run(basemerge.with_overlap(read, REPO, built))
    assert kept == hubfacts.Built(
        HEAD,
        "release/next",
        {"checks": "success", "conflict_paths": {"paths": ["a.py"], "total": 1}},
        hubfacts.Checked(True),
    )
    unknown = asyncio.run(basemerge.with_overlap(Read({OURS: [], THEIRS: []}), REPO, built))
    assert unknown.facts == {"checks": "success", "conflict_paths": None}


def test_the_coordinator_takes_only_a_list_in_form() -> None:
    assert basemerge.taken({"conflict_paths": {"paths": ["a.py"], "total": 3}}) == (("a.py",), 3)
    assert basemerge.taken({"conflict_paths": {"paths": [], "total": 0}}) == ((), 0)
    for wrong in (
        None,
        {},
        {"conflict_paths": None},
        {"conflict_paths": {"paths": "a.py", "total": 1}},
        {"conflict_paths": {"paths": ["a.py", 7], "total": 2}},
        {"conflict_paths": {"paths": ["a.py"], "total": True}},
        {"conflict_paths": {"paths": ["a.py", "b.py"], "total": 1}},
    ):
        assert basemerge.taken(wrong) is None, wrong


def test_the_switch() -> None:
    assert basemerge.enabled(Switches("dev", frozenset({"coordinator_base_merge"})))
    assert not basemerge.enabled(Switches("dev"))
    assert not basemerge.enabled(None)
