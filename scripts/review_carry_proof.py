#!/usr/bin/env python3
"""Whether a review of one head of a pull request stays valid at a later head that only takes the base branch in
(ADR-2930), judged in a clone with the comparison the hub uses (`agent_hub.pulls.own_change`):

    git fetch origin develop pull/<number>/head
    python3 scripts/review_carry_proof.py <reviewed head> <new head> [--base origin/develop]

The reviewed head is the one the review names, never a head a review was carried over to. The script prints one JSON
object and exits 0 when the review stays valid, 1 when it lapses and 2 when an argument does not read. It works in any
clone (call it by its path from there), needs only Python and Git, and writes nothing.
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
LISTS = frozenset(
    {
        "docs/test-results.csv",
        "docs/response-times.csv",
        "docs/platform/test-results.csv",
        "docs/platform/measurements/response-times.csv",
    }
)
"""The lists of every core repository (`agent_hub.pulls.lists`)."""
MAX_STEPS = 20
MAX_FILES = 300
"""The limits of the hub (`agent_hub.pulls.review_carry`), so both refuse the same heads."""
STATUS = {"A": "added", "D": "removed", "R": "renamed", "C": "copied"}


def git(*arguments: str) -> str:
    done = subprocess.run(["git", *arguments], capture_output=True, check=True)
    return done.stdout.decode("utf-8", "surrogateescape")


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
        patch = text[start + 1 :] if start >= 0 else None
        if patch is None and "\nsimilarity index 100%\n" in text:
            patch = ""  # a rename without a change
        found.append(own_change.File(name, status, previous, patch))
    return found


def content(revision: str, path: str) -> str:
    return git("show", f"{revision}:{path}") if holds("cat-file", "-e", f"{revision}:{path}") else ""


def blob(revision: str, path: str) -> str | None:
    name = f"{revision}:{path}"
    return git("rev-parse", name).strip() if holds("cat-file", "-e", name) else None


def walk(reviewed: str, head: str, base: str) -> str | None:
    """Why the commits from `head` back to `reviewed` are more than merges of the base branch, None if they are not."""
    commit = head
    for _ in range(MAX_STEPS):
        if commit == reviewed:
            return None
        parents = git("rev-list", "--parents", "-n", "1", commit).split()[1:]
        if len(parents) != 2:
            return "own_commit"
        if not holds("merge-base", "--is-ancestor", parents[1], base):
            return "other_branch"
        commit = parents[0]
    return None if commit == reviewed else "too_many"


def judge(reviewed: str, head: str, base: str) -> dict[str, Any]:
    answer: dict[str, Any] = {"reviewed_head": reviewed, "head": head, "valid": False}
    reason = walk(reviewed, head, base)
    if reason is not None:
        return {**answer, "reason": reason}
    places = (git("merge-base", base, reviewed).strip(), reviewed, git("merge-base", base, head).strip(), head)
    before, after = files(places[0], reviewed), files(places[2], head)
    if max(len(before), len(after)) >= MAX_FILES:
        return {**answer, "reason": "too_large"}
    found = own_change.difference(before, after)
    kept, changed = list(found.kept), []
    for name in found.changed:
        if name in LISTS and own_change.rows_kept(*(content(place, name) for place in places)):
            kept.append(name)
        elif name not in found.unpatched or not own_change.same_contents(*(blob(place, name) for place in places)):
            changed.append(name)
    if changed:
        return {**answer, "reason": "own_change", "files": changed}
    return {**answer, "valid": True, "proof": "lists" if kept else "patch", "kept": sorted(kept)}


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
