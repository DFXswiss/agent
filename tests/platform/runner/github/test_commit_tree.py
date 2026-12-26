"""`merge_base.commit_tree`: the root tree of a commit from GitHub's recursive listing. Asked with a commit, GitHub's
trees API names the commit in the answer's `sha`, not the tree (production incident of 2026-12-24: every commit, merge
of the base and rebase was refused because the runner expected the tree there and took the answer as invalid)."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from agent_runner.github import gitobj, merge_base
from agent_runner.github.client import GitHubError
from agent_runner.operations.extensions import OperationFailed

from .conftest import REPO
from .run10_kit import NoGit

COMMIT = "c" * 40
BLOB = gitobj.blob_sha(b"x\n")
FILES = {"a": (gitobj.FILE_MODE, BLOB), "dir/b": (gitobj.EXEC_MODE, BLOB)}
SUBTREE = gitobj.trees(FILES)["dir"]
ROOT = gitobj.build_tree(FILES)
LISTING = [
    {"path": "a", "mode": gitobj.FILE_MODE, "type": "blob", "sha": BLOB},
    {"path": "dir", "mode": "040000", "type": "tree", "sha": SUBTREE},
    {"path": "dir/b", "mode": gitobj.EXEC_MODE, "type": "blob", "sha": BLOB},
]


class Answers(NoGit):
    """A client that lists `entries` for the commit under the ID `named`."""

    def __init__(self, named: str, entries: list[dict[str, str]], *, truncated: bool = False) -> None:
        self.named, self.entries, self.truncated = named, entries, truncated
        self.paths: list[str] = []

    async def request(self, _method: str, path: str, **_: Any) -> Any:
        self.paths.append(path)
        return SimpleNamespace(data={"sha": self.named, "tree": self.entries, "truncated": self.truncated})


def tree_of(client: Any) -> str:
    return asyncio.run(merge_base.commit_tree(client, REPO, COMMIT, gitobj.SHA1))


def test_an_answer_that_names_the_commit_gives_the_tree_its_entries_make() -> None:
    client = Answers(COMMIT, LISTING)
    assert tree_of(client) == ROOT
    assert client.paths == [f"/repos/{REPO}/git/trees/{COMMIT}"]  # one request, no read of the commit


def test_a_cut_listing_is_refused_without_another_request() -> None:
    client = Answers(COMMIT, LISTING[:1], truncated=True)
    with pytest.raises(OperationFailed) as raised:
        tree_of(client)
    assert raised.value.code == "size_exceeded"
    assert client.paths == [f"/repos/{REPO}/git/trees/{COMMIT}"]


@pytest.mark.parametrize(
    "client",
    [
        Answers(COMMIT, [LISTING[0], {**LISTING[1], "sha": "d" * 40}, LISTING[2]]),  # a subtree its entries do not make
        Answers(COMMIT, LISTING[2:]),  # an entry below a directory that is not listed
        Answers("d" * 64, LISTING),  # an ID of another object format
        Answers("d" * 40, LISTING),  # neither the commit nor the tree the entries make
    ],
)
def test_an_answer_without_a_tree_is_invalid(client: Answers) -> None:
    with pytest.raises(GitHubError, match="invalid_response"):
        tree_of(client)
