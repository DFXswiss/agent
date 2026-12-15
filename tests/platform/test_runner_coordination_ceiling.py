"""E-88: the allow-lists of coordination on the device only shrink (KONZEPT E-88, ADR-1316 section 6).

`test_runner_coordination.py` keeps the files of `runner_coordination/` equal to what the device holds and the
`ceiling` of each work package's file equal to its entries. This suite compares them with the files at the merge base
of `origin/develop` and HEAD, as `test_runner_decisions.py` does for ADR-820: per work package, its `ceiling` and its
entries may only go down, and a package file the base does not have counts from zero, so new coordination on the
device fails even when it is listed. A rename of an entry, or its move to another package, keeps the counts only where
neither package grows. Nothing is compared before the files reached the base. The suite needs the history of
`origin/develop` and therefore runs with the heavy suite (`tests/platform/light-consistency-inventory.md`).
"""

from __future__ import annotations

import json
import subprocess
from collections import Counter
from pathlib import Path

import pytest

from tests.platform import test_runner_coordination as guard

ROOT = guard.ROOT
BASE_REF = "origin/develop"


def growth(base: dict[str, dict[str, object]], head: dict[str, dict[str, object]]) -> list[str]:
    """What the head adds against the base, per work package: a higher `ceiling`, or more entries."""
    if not base:
        return []
    problems: list[str] = []
    for stem, document in sorted(head.items()):
        if stem == guard.EXECUTION_FILE:
            continue
        before, after = base.get(stem, {}).get("ceiling", 0), document.get("ceiling", 0)
        if isinstance(before, int) and isinstance(after, int) and after > before:
            problems.append(f"{stem}: ceiling {after}, {before} at the base")
    counted_before = Counter(guard.coordination(base).values())
    counted_after = Counter(guard.coordination(head).values())
    problems += [
        f"{package}: {count} entries, {counted_before[package]} at the base"
        for package, count in sorted(counted_after.items())
        if count > counted_before[package]
    ]
    return problems


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)


def base_documents(root: Path, ref: str = BASE_REF) -> dict[str, dict[str, object]]:
    """The allow-list files at the merge base of `ref` and HEAD; empty before they reached the base."""
    found = _git(root, "merge-base", ref, "HEAD")
    if found.returncode != 0:
        pytest.fail(f"git merge-base {ref} HEAD failed: {found.stderr.strip()} (fetch {ref} first)")
    base = found.stdout.strip()
    folder = guard.ALLOW_LISTS.relative_to(guard.ROOT).as_posix()
    documents: dict[str, dict[str, object]] = {}
    for name in sorted(_git(root, "ls-tree", "--name-only", f"{base}:{folder}").stdout.split()):
        if name.endswith(".json"):
            document = json.loads(_git(root, "show", f"{base}:{folder}/{name}").stdout)
            assert isinstance(document, dict), name
            documents[name.removesuffix(".json")] = document
    return documents


def test_the_allow_lists_only_shrink() -> None:
    assert growth(base_documents(ROOT), guard.load_allow_lists()) == [], (
        "coordination on the device grew (KONZEPT E-88, ADR-1316): build it in the hub instead"
    )


def test_the_growth_check_finds_every_raise() -> None:
    base: dict[str, dict[str, object]] = {
        "execution": {"tasks": {"b": "execution:VM"}},
        "P3": {"ceiling": 1, "tasks": {"a": "P3"}},
        "P2": {"ceiling": 1, "requests": {"k": "P2"}},
    }
    assert growth({}, base) == []
    assert growth(base, base) == []
    shrunk: dict[str, dict[str, object]] = {"P3": {"ceiling": 1, "tasks": {"a": "P3"}}}
    assert growth(base, shrunk) == []
    more: dict[str, dict[str, object]] = {**shrunk, "execution": {"tasks": {"b": "execution:VM", "c": "execution:VM"}}}
    assert growth(base, more) == []
    grown: dict[str, dict[str, object]] = {"P3": {"ceiling": 2, "tasks": {"a": "P3", "c": "P3"}}}
    assert growth(base, grown) == ["P3: ceiling 2, 1 at the base", "P3: 2 entries, 1 at the base"]
    new: dict[str, dict[str, object]] = {**shrunk, "P9": {"ceiling": 1, "tasks": {"c": "P9"}}}
    assert growth(base, new) == ["P9: ceiling 1, 0 at the base", "P9: 1 entries, 0 at the base"]
    moved: dict[str, dict[str, object]] = {"P3": {"ceiling": 0}, "P2": {"ceiling": 1, "requests": {"k": "P2"}}}
    assert growth(base, moved) == []


def test_the_base_is_read_from_git(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "-q", "-b", "develop")
    git("config", "user.email", "guard@example.invalid")
    git("config", "user.name", "guard")
    git("commit", "-q", "--allow-empty", "-m", "before the lists")
    git("update-ref", "refs/remotes/origin/develop", "HEAD")
    assert base_documents(tmp_path) == {}
    folder = tmp_path / guard.ALLOW_LISTS.relative_to(guard.ROOT)
    folder.mkdir(parents=True)
    (folder / "P3.json").write_text('{"ceiling": 1, "tasks": {"a": "P3"}}', encoding="utf-8")
    (folder / "notes.txt").write_text("not an allow-list", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "the lists")
    git("update-ref", "refs/remotes/origin/develop", "HEAD")
    assert base_documents(tmp_path) == {"P3": {"ceiling": 1, "tasks": {"a": "P3"}}}
    with pytest.raises(pytest.fail.Exception, match="fetch origin/elsewhere first"):
        base_documents(tmp_path, "origin/elsewhere")
