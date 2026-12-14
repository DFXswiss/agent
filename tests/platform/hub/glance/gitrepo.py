"""A real git repository for the stage tests and a `Source` that answers from it as GitHub's comparisons would.

`GitRepo` builds the history of a repository with the branches `develop`, `staging` and `main` with real git
commands in a temporary directory: commits, merges with a merge commit (GitHub's "Create a merge commit"), squash
merges ("Squash and merge"), and a reset of a branch (a force push). `GitSource` answers `Ref.compare(headRef: sha)`
from that repository: `IDENTICAL` for the head itself, `BEHIND` for an ancestor of the head, `AHEAD` for a
descendant, `DIVERGED` otherwise, and `behindBy` as `git rev-list --count <sha>..<head>` - what GitHub's comparison
counts - and None for a commit or a branch git does not know. The merge commits of pull requests are those the test
names. Every question is recorded.
"""

from __future__ import annotations

import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path

from agent_hub.glance.stages import Answer, Compared

ENV = {
    "GIT_AUTHOR_NAME": "Test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "Test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
    "GIT_CONFIG_NOSYSTEM": "1",
    "HOME": "/nonexistent",
    "PATH": "/usr/bin:/bin:/usr/local/bin",
}


class GitRepo:
    """A repository with `develop`, `staging` and `main`, all at one first commit."""

    def __init__(self, root: Path) -> None:
        self.root = root
        root.mkdir(parents=True, exist_ok=True)
        self.git("init", "-q", "-b", "main")
        self.counter = 0
        self.commit("main", "first")
        self.git("branch", "develop")
        self.git("branch", "staging")

    def git(self, *args: str) -> str:
        done = subprocess.run(["git", "-C", str(self.root), *args], env=ENV, check=True, capture_output=True, text=True)
        return done.stdout.strip()

    def head(self, branch: str) -> str:
        return self.git("rev-parse", f"refs/heads/{branch}")

    def commit(self, branch: str, name: str) -> str:
        """A new commit on `branch` that adds the file `name`."""
        if self.counter:  # the first commit is made on the unborn `main`
            self.git("checkout", "-q", branch)
        self.counter += 1
        (self.root / name).write_text(f"{name} {self.counter}\n", encoding="utf-8")
        self.git("add", name)
        self.git("commit", "-q", "-m", name)
        return self.head(branch)

    def feature(self, name: str, base: str = "develop") -> str:
        """A feature branch from `base` with one commit; its name."""
        self.git("checkout", "-q", "-b", name, base)
        self.commit(name, f"{name}.txt")
        return name

    def merge(self, into: str, source: str) -> str:
        """GitHub's merge commit of `source` into `into`; the merge commit."""
        self.git("checkout", "-q", into)
        self.git("merge", "-q", "--no-ff", "-m", f"Merge {source}", source)
        return self.head(into)

    def squash(self, into: str, source: str) -> str:
        """GitHub's squash merge of `source` into `into`: one new commit with the content; that commit."""
        self.git("checkout", "-q", into)
        self.git("merge", "-q", "--squash", source)
        self.git("commit", "-q", "-m", f"Squash {source}")
        return self.head(into)

    def reset(self, branch: str, sha: str) -> None:
        """A force push of `branch` to `sha`."""
        self.git("checkout", "-q", "--detach")
        self.git("branch", "-f", branch, sha)

    def known(self, sha: str) -> bool:
        done = subprocess.run(
            ["git", "-C", str(self.root), "cat-file", "-e", f"{sha}^{{commit}}"],
            env=ENV,
            capture_output=True,
            check=False,
        )
        return done.returncode == 0

    def ancestor(self, sha: str, of: str) -> bool:
        done = subprocess.run(
            ["git", "-C", str(self.root), "merge-base", "--is-ancestor", sha, of],
            env=ENV,
            capture_output=True,
            check=False,
        )
        return done.returncode == 0


class GitSource:
    """GitHub's answers from a `GitRepo` (module docstring)."""

    def __init__(self, repo: GitRepo, merges: Mapping[int, str | None] | None = None) -> None:
        self.repo = repo
        self.merges = dict(merges or {})
        self.asked: list[tuple[tuple[tuple[str, str], ...], tuple[int, ...]]] = []

    def compare(self, branch: str, sha: str) -> Compared | None:
        try:
            head = self.repo.head(branch)
        except subprocess.CalledProcessError:
            return None
        if not self.repo.known(sha):
            return None
        behind = int(self.repo.git("rev-list", "--count", f"{sha}..{head}"))
        if sha == head:
            return Compared("IDENTICAL", 0)
        if self.repo.ancestor(sha, head):
            return Compared("BEHIND", behind)
        if self.repo.ancestor(head, sha):
            return Compared("AHEAD", behind)
        return Compared("DIVERGED", behind)

    def _head(self, branch: str) -> str | None:
        try:
            return self.repo.head(branch)
        except subprocess.CalledProcessError:
            return None

    async def ask(self, compares: Sequence[tuple[str, str]], pulls: Sequence[int]) -> Answer:
        self.asked.append((tuple(compares), tuple(pulls)))
        return Answer(
            {(branch, sha): self.compare(branch, sha) for branch, sha in compares},
            {number: self.merges.get(number) for number in pulls},
            {branch: self._head(branch) for branch, _ in compares},
        )
