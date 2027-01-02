#!/usr/bin/env python3
"""Whether a review of one head of a pull request stays valid at a later head that only takes the base branch in
(ADR-2930) or changes only CSV files (ADR-3588), judged in a clone with the comparison the hub uses
(`agent_hub.pulls.own_change`):

    git fetch origin <base branch> pull/<number>/head
    python3 scripts/review_carry_proof.py <reviewed head> <new head> [--base origin/<base branch>]

It judges a pull request of any repository the same way; without `--base` the base branch is `develop`. The base
branch has to be the working branch of the repository: into any other branch the hub carries no review, nor for a pull
request whose base branch was ever changed or rewritten, which no clone knows: look at its timeline. The reviewed head
is the one the review names, never a head a review was carried over to. The script prints one JSON object and exits 0
when the review stays valid, 1 when it lapses, as at a head that changes no file against its base, and 2 when an
argument does not read. It works in any clone (call it by its path from there), needs only Python and Git, and writes
nothing.
"""

from __future__ import annotations

import argparse
import dataclasses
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
    """What the comparison needs proves nothing: `too_large` (a text over `MAX_TEXT_BYTES`, a change of `MAX_FILES`
    files) or `unreadable` (a text that is no UTF-8, a merge with more than one merge base)."""


def output(*arguments: str) -> bytes:
    """What Git prints; a path among the arguments is that very path, never a pattern (`:(glob)*.csv` is a name)."""
    return subprocess.run(["git", "--literal-pathspecs", *arguments], capture_output=True, check=True).stdout


def git(*arguments: str) -> str:
    return output(*arguments).decode("utf-8", "surrogateescape")


def holds(*arguments: str) -> bool:
    return subprocess.run(["git", *arguments], capture_output=True, check=False).returncode == 0


def changes(base: str, head: str) -> list[Any]:
    """The files `head` changed against `base`, without their patches: a caller counts them before it loads one."""
    fields = git("diff", "--no-ext-diff", "-M", "--name-status", "-z", base, head).split("\0")
    found = []
    while fields and fields[0]:
        status = STATUS.get(fields.pop(0)[0], "modified")
        previous = fields.pop(0) if status in ("renamed", "copied") else None
        found.append(own_change.File(fields.pop(0), status, previous))
    return found


def patched(file: Any, base: str, head: str) -> Any:
    """A changed file with its patch; a CSV file that is a plain data file has none, because no row of it is read."""
    if own_change.is_list(file) and own_change.data(entries(file, (base, head))):
        return file
    paths = [file.name] if file.previous is None else [file.previous, file.name]
    text = git("diff", "--no-ext-diff", "--no-color", "-M", "-U3", base, head, "--", *paths)
    start = text.find("\n@@ ")
    return dataclasses.replace(file, patch=text[start + 1 :]) if start >= 0 else file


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
    found = git("ls-tree", "-z", revision, "--", path)
    if not found:
        return None
    mode, _kind, blob = found.split("\t", 1)[0].split(" ")
    return mode, blob


def entries(file: Any, places: tuple[str, ...]) -> tuple[Any, ...]:
    """A file at the two merge bases, under its earlier name, and at the two heads, or at the parent of a commit and at
    the commit."""
    return tuple(entry(place, file.name if at % 2 else file.base_name) for at, place in enumerate(places))


def only_lists(parent: str, commit: str) -> list[str] | None:
    """The CSV files a commit changed, None when it changed anything else or one is no plain data file before or after
    it."""
    changed = own_change.plain(changes(parent, commit))
    if not all(own_change.is_list(file) for file in changed):
        return None
    if len(changed) >= MAX_FILES:
        raise Unproven("too_large")
    if all(own_change.data(entries(file, (parent, commit))) for file in changed):
        return [file.name for file in changed]
    return None


def walk(reviewed: str, head: str, base: str) -> tuple[str | None, set[str] | None, list[tuple[str, str, str]]]:
    """Why the commits from `head` back to `reviewed` are more than merges of the base branch and commits that change
    only CSV files, None if they are not, the files such commits changed, None without one, and the merges, the oldest
    first: the first parent, the merged commit and the merge."""
    commit, own = head, None
    merges: list[tuple[str, str, str]] = []
    for _ in range(MAX_STEPS):
        if commit == reviewed:
            return None, own, merges[::-1]
        parents = git("rev-list", "--parents", "-n", "1", commit).split()[1:]
        if len(parents) == 1:
            changed = only_lists(parents[0], commit)
            if changed is None:
                return "own_commit", None, []
            own = {*(own or ()), *changed}
        elif len(parents) != 2:
            return "own_commit", None, []
        elif not holds("merge-base", "--is-ancestor", parents[1], base):
            return "other_branch", None, []
        else:
            merges.append((parents[0], parents[1], commit))
        commit = parents[0]
    return (None if commit == reviewed else "too_many"), own, merges[::-1]


def not_by_default(files: list[Any], places: tuple[str, str, str, str], work: list[int]) -> list[Any]:
    """The files Git may have merged with another merge than its default one, as far as the commits tell: a
    `.gitattributes` for them can name one (`own_change.merged_by_default`) or is no regular file."""
    names = {file.name: own_change.attribute_files(file) for file in files}
    found = {name: [entry(place, name) for place in places] for held in names.values() for name in held}
    if not all(own_change.regular(held) for held in found.values()):
        return files
    texts = {
        name: {blob[1]: content(place, name) or "" for place, blob in zip(places, held, strict=True) if blob}
        for name, held in found.items()
    }
    return [
        file
        for file in files
        if not own_change.merged_by_default(
            file, [text for name in names[file.name] for text in texts[name].values()], work
        )
    ]


def settled(file: Any, places: tuple[str, str, str, str], work: list[int]) -> str | None:
    """What proves that a file both sides changed is no change of the pull request's own (`own_change.resolved`)."""
    names = (file.base_name, file.name, file.base_name, file.name)
    texts = [content(place, name) for place, name in zip(places, names, strict=True)]
    proof: str | None = own_change.resolved(file, texts, entries(file, places), work)
    if proof != own_change.CONFLICT or texts[0] is None or texts[2] is not None:
        return proof
    # a file the base branch renamed is in no conflict under its earlier name
    dropped = changes(places[0], places[2])
    if len(dropped) >= MAX_FILES:
        raise Unproven("too_large")
    gone = any((change.name, change.status) == (file.base_name, "removed") for change in dropped)
    return proof if gone else None


def directory(tree: str) -> dict[str, tuple[str, str]]:
    """The entries of a directory, their modes as `own_change` names them."""
    found = {}
    for line in git("ls-tree", "-z", tree).split("\0")[:-1]:
        fields, name = line.split("\t", 1)
        mode, _kind, blob = fields.split(" ")
        found[name] = (mode.lstrip("0"), blob)
    return found


def by_trees(parent: str, merged: str, commit: str) -> list[str] | None:
    """The files a merge commit keeps although they are not the merge of both sides, where its trees prove that it holds
    nothing else (`own_change.trees`), None where they do not; as `_by_trees` in the hub."""
    olds = git("merge-base", "--all", merged, parent).split()
    if len(olds) == 2:
        olds += git("merge-base", "--all", *olds).split()
    if len(olds) not in (1, 3):
        return None
    roots = [git("rev-parse", f"{sha}^{{tree}}").strip() for sha in (*olds, parent, merged, commit)]
    steps = own_change.trees(roots[:-3], *roots[-3:])
    left = None
    try:
        wanted = next(steps)
        while True:
            wanted = steps.send({tree: directory(tree) for tree in wanted})
    except StopIteration as done:
        left = done.value
    return None if left is None else of_left(left, (olds[0], parent, merged, commit))


def of_left(left: Any, places: tuple[str, str, str, str]) -> list[str] | None:
    """`by_trees` for the files the trees leave open, by their texts."""
    work = own_change.budget()
    open_files, came = list(left.files), list(left.came)
    for lost in left.gone:
        for renamed in own_change.renames(lost, came):
            if of_texts(renamed, work) == own_change.AUTOMATIC:
                came = [item for item in came if item.file.name != renamed.file.name]
                break
        else:
            open_files.append(lost)
    conflicts = []
    for item in (*open_files, *came):
        proof = of_texts(item, work)
        if proof == own_change.CONFLICT and dropped(item, places):
            conflicts.append(item)
        elif proof != own_change.AUTOMATIC:
            return None
    settled_files = [item.file for item in conflicts if own_change.both_hold(item.entries)]
    if settled_files and not_by_default(settled_files, places, work):
        return None
    return [*left.lists, *(item.file.name for item in conflicts)]


def of_texts(item: Any, work: list[int]) -> str | None:
    """What the texts of a file the trees leave open say of it."""
    if None not in item.entries and not own_change.merged_modes(item.entries):
        return None
    texts = [None if blob is None else output("cat-file", "blob", blob[1]) for blob in item.entries]
    if any(text is not None and (b"\0" in text or len(text) > MAX_TEXT_BYTES) for text in texts):
        return None
    decoded = [None if text is None else text.decode("utf-8", "surrogateescape") for text in texts]
    proof: str | None = own_change.resolved(item.file, decoded, item.entries, work)
    return proof


def dropped(item: Any, places: tuple[str, str, str, str]) -> bool:
    """Whether a side that no longer has a file in conflict removed it and did not rename it."""
    if item.entries[0] is None:
        return True
    gone = [places[at] for at in (1, 2) if item.entries[at] is None]
    return all(
        any((change.name, change.status) == (item.file.name, "removed") for change in changes(places[0], place))
        for place in gone
    )


def judge(reviewed: str, head: str, base: str) -> dict[str, Any]:
    answer: dict[str, Any] = {"reviewed_head": reviewed, "head": head, "valid": False}
    try:
        reason, own, merges = walk(reviewed, head, base)
    except Unproven as error:
        return {**answer, "reason": str(error)}
    kept = set(own or ())
    if reason == "too_many" and merges:  # the new head as the one merge of the newest merged commit
        proved = by_trees(reviewed, merges[-1][1], head)
        if proved is None:
            return {**answer, "reason": reason}
        kept, merges = kept | set(proved), []
    elif reason is not None:
        return {**answer, "reason": reason}
    work = own_change.budget()  # of all merges together
    for parent, merged, commit in merges:
        found = compared(parent, merged, commit, work)
        if "reason" in found:
            proved = by_trees(parent, merged, commit)
            if proved is None:
                return {**answer, "merge": commit, **found}
            found = {"kept": proved}
        kept |= set(found["kept"])
    if not changes(git("merge-base", base, head).strip(), head):  # nothing is left of what was reviewed, as in the hub
        return {**answer, "reason": "own_change", "files": []}
    return {**answer, "valid": True, "proof": "patch" if own is None and not kept else "lists", "kept": sorted(kept)}


def compared(parent: str, merged: str, commit: str, work: list[int]) -> dict[str, Any]:
    """The answer of one merge: the `reason` it leaves another own change than its first parent has, else the files it
    `kept` because they are CSV files or were in conflict in it."""
    old_base, new_base = (git("merge-base", merged, head).strip() for head in (parent, commit))
    places = (old_base, parent, new_base, commit)
    first, second = changes(old_base, parent), changes(new_base, commit)
    if max(len(first), len(second)) >= MAX_FILES:
        return {"reason": "too_large"}
    if len(git("merge-base", "--all", merged, parent).split()) > 1:
        return {"reason": "unreadable"}  # Git merged them first, into texts no commit holds
    first = [patched(file, old_base, parent) for file in first]
    second = [patched(file, new_base, commit) for file in second]
    before, after = own_change.plain(first, second), own_change.plain(second, first)
    shared = {file.name: entries(file, places) for file in own_change.common(before, after)}
    found = own_change.difference(before, after, shared)
    changed = list(found.changed)
    try:
        proofs = proven(found, places, shared, work)
    except Unproven as error:
        if not changed:
            return {"reason": str(error)}
        proofs = {}
    changed += [name for name, proof in proofs.items() if proof is None]
    if changed:
        return {"reason": "own_change", "files": sorted(changed)}
    return {"kept": [*found.lists, *(name for name, proof in proofs.items() if proof == own_change.CONFLICT)]}


def proven(
    found: Any, places: tuple[str, str, str, str], shared: dict[str, Any], work: list[int]
) -> dict[str, str | None]:
    """What proves each file whose text decides (`settled`), None where nothing does; `shared` has the entries of the
    files, `work` the steps left for all of them."""
    unsure = [*found.markdown, *found.merged]
    for file in found.moved:
        old_base, new_base = (content(place, file.base_name) or "" for place in (places[0], places[2]))
        if not own_change.certain(file, old_base, new_base, shared[file.name], work):
            unsure.append(file)
    proofs: dict[str, str | None] = {}
    for file in unsure:
        proofs[file.name] = settled(file, places, work)
    conflicts = [
        file for file in unsure if proofs[file.name] == own_change.CONFLICT and own_change.both_hold(shared[file.name])
    ]
    if None not in proofs.values():
        proofs |= {file.name: None for file in not_by_default(conflicts, places, work)}
    return proofs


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
