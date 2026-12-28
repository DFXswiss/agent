#!/usr/bin/env python3
"""Whether a review of one head of a pull request stays valid at a later head that only takes the base branch in
(ADR-2930) or changes only CSV files (ADR-3560), judged in a clone with the comparison the hub uses
(`agent_hub.pulls.own_change`):

    git fetch origin <base branch> pull/<number>/head
    python3 scripts/review_carry_proof.py <reviewed head> <new head> [--base origin/<base branch>]

It judges a pull request of any repository the same way; without `--base` the base branch is `develop`. The base
branch has to be the working branch of the repository: into any other branch the hub carries no review, nor for a pull
request whose base branch was ever changed or rewritten, which no clone knows: look at its timeline. The reviewed head
is the one the review names, never a head a review was carried over to. The script prints one JSON object and exits 0
when the review stays valid, 1 when it lapses and 2 when an argument does not read. It works in any clone (call it by
its path from there), needs only Python and Git, and writes nothing.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any


def comparison() -> ModuleType:
    """`agent_hub.pulls.own_change` by its path: the comparison alone, so the script needs no installed hub."""
    path = Path(__file__).resolve().parents[1] / "src" / "agent_hub" / "pulls" / "own_change.py"
    spec = importlib.util.spec_from_file_location("review_carry_own_change", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # a dataclass looks its module up while the module runs
    spec.loader.exec_module(module)
    return module


own_change = comparison()
MAX_STEPS = 20
MAX_FILES = 300
MAX_TEXT_BYTES = 5 * 1024 * 1024
"""The limits of the hub (`agent_hub.pulls.review_carry`), so both refuse the same heads."""
STATUS = {"A": "added", "D": "removed", "R": "renamed", "C": "copied"}


class Unproven(Exception):
    """A text the comparison needs proves nothing: `too_large` (over `MAX_TEXT_BYTES`) or `unreadable` (no UTF-8)."""


def output(*arguments: str) -> bytes:
    return subprocess.run(["git", *arguments], capture_output=True, check=True).stdout


def git(*arguments: str) -> str:
    return output(*arguments).decode("utf-8", "surrogateescape")


def holds(*arguments: str) -> bool:
    return subprocess.run(["git", *arguments], capture_output=True, check=False).returncode == 0


def files(base: str, head: str) -> list[Any]:
    """The own change of `head` against its merge base `base`, one entry per file."""
    fields = git("diff", "--no-ext-diff", "-M", "--name-status", "-z", base, head).split("\0")
    found = []
    while fields and fields[0]:
        status = STATUS.get(fields.pop(0)[0], "modified")
        previous = fields.pop(0) if status in ("renamed", "copied") else None
        name = fields.pop(0)
        paths = [name] if previous is None else [previous, name]
        text = git("diff", "--no-ext-diff", "--no-color", "-M", "-U3", base, head, "--", *paths)
        start = text.find("\n@@ ")
        found.append(own_change.File(name, status, previous, text[start + 1 :] if start >= 0 else None))
    return list(own_change.plain(found))


def content(revision: str, path: str) -> str | None:
    """The text of a file at a commit, None where it is absent."""
    if not holds("cat-file", "-e", f"{revision}:{path}"):
        return None
    if int(git("cat-file", "-s", f"{revision}:{path}")) > MAX_TEXT_BYTES:
        raise Unproven("too_large")
    try:
        return output("show", f"{revision}:{path}").decode()
    except UnicodeDecodeError:
        raise Unproven("unreadable") from None


def entry(revision: str, path: str) -> tuple[str, str] | None:
    """The mode and the blob ID of a file at a commit, None where it is absent."""
    found = git("--literal-pathspecs", "ls-tree", "-z", revision, "--", path)
    if not found:
        return None
    mode, _kind, blob = found.split("\t", 1)[0].split(" ")
    return mode, blob


def entries(file: Any, places: tuple[str, str, str, str]) -> tuple[Any, ...]:
    """A file at the two merge bases, under its earlier name, and at the two heads."""
    names = (file.base_name, file.name, file.base_name, file.name)
    return tuple(entry(place, name) for place, name in zip(places, names, strict=True))


def walk(reviewed: str, head: str, base: str) -> tuple[str | None, bool]:
    """Why the commits from `head` back to `reviewed` are more than merges of the base branch and commits that change
    only CSV files, None if they are not, and whether there is such a commit of the branch's own."""
    commit, own = head, False
    for _ in range(MAX_STEPS):
        if commit == reviewed:
            return None, own
        parents = git("rev-list", "--parents", "-n", "1", commit).split()[1:]
        if len(parents) == 1:
            if not all(own_change.is_list(file) for file in files(parents[0], commit)):
                return "own_commit", True
            own = True
        elif len(parents) != 2:
            return "own_commit", True
        elif not holds("merge-base", "--is-ancestor", parents[1], base):
            return "other_branch", own
        commit = parents[0]
    return (None if commit == reviewed else "too_many"), own


def settled(file: Any, places: tuple[str, str, str, str]) -> str | None:
    """What proves that a file both sides changed is no change of the pull request's own (`own_change.resolved`)."""
    names = (file.base_name, file.name, file.base_name, file.name)
    texts = [content(place, name) for place, name in zip(places, names, strict=True)]
    proof: str | None = own_change.resolved(file, texts)
    if proof is None or texts[0] is None or texts[2] is not None:
        return proof
    # a file the base branch renamed is in no conflict under its earlier name
    changes = files(places[0], places[2])
    gone = any((change.name, change.status) == (file.base_name, "removed") for change in changes)
    return proof if gone else None


def judge(reviewed: str, head: str, base: str) -> dict[str, Any]:
    answer: dict[str, Any] = {"reviewed_head": reviewed, "head": head, "valid": False}
    reason, own = walk(reviewed, head, base)
    if reason is not None:
        return {**answer, "reason": reason}
    places = (git("merge-base", base, reviewed).strip(), reviewed, git("merge-base", base, head).strip(), head)
    before, after = files(places[0], reviewed), files(places[2], head)
    if max(len(before), len(after)) >= MAX_FILES:
        return {**answer, "reason": "too_large"}
    shared = {file.name: entries(file, places) for file in own_change.common(before, after)}
    found = own_change.difference(before, after, shared)
    changed = list(found.changed)
    try:
        proofs = proven(found, places, shared)
    except Unproven as error:
        if not changed:
            return {**answer, "reason": str(error)}
        proofs = {}
    changed += [name for name, proof in proofs.items() if proof is None]
    if changed:
        return {**answer, "reason": "own_change", "files": sorted(changed)}
    kept = [*found.lists, *(name for name, proof in proofs.items() if proof == own_change.CONFLICT)]
    return {**answer, "valid": True, "proof": "lists" if own or kept else "patch", "kept": sorted(kept)}


def proven(found: Any, places: tuple[str, str, str, str], shared: dict[str, Any]) -> dict[str, str | None]:
    """What proves each file whose text decides (`settled`), None where nothing does; `shared` has the entries of the
    files."""
    unsure = [*found.markdown, *found.merged]
    for file in found.moved:
        old_base, new_base = (content(place, file.base_name) or "" for place in (places[0], places[2]))
        if not own_change.certain(file, old_base, new_base, shared[file.name]):
            unsure.append(file)
    return {file.name: settled(file, places) for file in unsure}


def main() -> int:
    parser = argparse.ArgumentParser(description="Whether a review stays valid at a later head (ADR-2930).")
    parser.add_argument("reviewed", help="the head the review names")
    parser.add_argument("head", help="the new head of the pull request")
    parser.add_argument("--base", default="origin/develop", help="the base branch (default: origin/develop)")
    given = parser.parse_args()
    try:
        names = (given.reviewed, given.head, given.base)
        commits = [git("rev-parse", "--verify", f"{name}^{{commit}}").strip() for name in names]
    except subprocess.CalledProcessError as error:
        print(error.stderr.decode(errors="replace").strip(), file=sys.stderr)
        return 2
    answer = judge(*commits)
    print(json.dumps(answer, indent=2))
    return 0 if answer["valid"] else 1


if __name__ == "__main__":
    sys.exit(main())
