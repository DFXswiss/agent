"""E-88: the allow-list of coordination on the device only shrinks (KONZEPT E-88, ADR-1316 section 6).

`test_runner_coordination.py` keeps `runner_coordination/allow.json` equal to what the device holds and its `ceiling`
equal to its coordination entries. This suite compares the list with the one at the merge base of `origin/develop`
and HEAD, as `test_runner_decisions.py` does for ADR-820: the `ceiling` and the coordination entries of every work
package may only go down, so new coordination on the device fails even when it is listed. Nothing is compared before
the list reached the base. It needs the history of `origin/develop` and therefore runs with the heavy suite
(`tests/platform/light-consistency-inventory.md`).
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


def growth(base: dict[str, object] | None, head: dict[str, object]) -> list[str]:
    """What the head adds against the base: a higher ceiling, or more coordination entries of a work package."""
    if base is None:
        return []
    problems: list[str] = []
    before, after = base.get("ceiling"), head.get("ceiling")
    if isinstance(before, int) and isinstance(after, int) and after > before:
        problems.append(f"ceiling {after}, {before} at the base")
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


def base_document(root: Path, ref: str = BASE_REF) -> dict[str, object] | None:
    """The allow-list at the merge base of `ref` and HEAD; None before it reached the base."""
    found = _git(root, "merge-base", ref, "HEAD")
    if found.returncode != 0:
        pytest.fail(f"git merge-base {ref} HEAD failed: {found.stderr.strip()} (fetch {ref} first)")
    path = guard.ALLOW_LIST.relative_to(guard.ROOT).as_posix()
    shown = _git(root, "show", f"{found.stdout.strip()}:{path}")
    if shown.returncode != 0:
        return None
    document = json.loads(shown.stdout)
    assert isinstance(document, dict)
    return document


def test_the_allow_list_only_shrinks() -> None:
    assert growth(base_document(ROOT), guard.load()) == [], (
        "coordination on the device grew (KONZEPT E-88, ADR-1316): build it in the hub instead"
    )


def test_the_growth_check_finds_every_raise() -> None:
    base: dict[str, object] = {"ceiling": 2, "tasks": {"a": "P3", "b": "execution:VM"}, "requests": {"k": "P2"}}
    assert growth(None, base) == []
    assert growth(base, base) == []
    shrunk: dict[str, object] = {"ceiling": 1, "tasks": {"a": "P3"}}
    assert growth(base, shrunk) == []
    moved: dict[str, object] = {"ceiling": 2, "tasks": {"a": "P3", "c": "P3"}}
    assert growth(base, moved) == ["P3: 2 entries, 1 at the base"]
    raised: dict[str, object] = {"ceiling": 3, "tasks": {"a": "P3", "c": "P9"}, "requests": {"k": "P2"}}
    assert growth(base, raised) == ["ceiling 3, 2 at the base", "P9: 1 entries, 0 at the base"]


def test_the_base_is_read_from_git(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "-q", "-b", "develop")
    git("config", "user.email", "guard@example.invalid")
    git("config", "user.name", "guard")
    git("commit", "-q", "--allow-empty", "-m", "before the list")
    git("update-ref", "refs/remotes/origin/develop", "HEAD")
    assert base_document(tmp_path) is None
    listed = tmp_path / guard.ALLOW_LIST.relative_to(guard.ROOT)
    listed.parent.mkdir(parents=True)
    listed.write_text('{"ceiling": 1, "tasks": {"a": "P3"}}', encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "the list")
    git("update-ref", "refs/remotes/origin/develop", "HEAD")
    assert base_document(tmp_path) == {"ceiling": 1, "tasks": {"a": "P3"}}
    with pytest.raises(pytest.fail.Exception, match="fetch origin/elsewhere first"):
        base_document(tmp_path, "origin/elsewhere")
