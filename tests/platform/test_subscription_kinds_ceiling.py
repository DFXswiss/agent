"""ADR-3383: the allow-list of places that treat one subscription kind apart from the others only shrinks.

`make platform-lint` fails when a file holds more places than its entry in `tests/platform/subscription_kinds/` allows
(`scripts/subscription_kinds.py`). This suite compares the list with the one at the merge base of `origin/develop` and
HEAD: an entry may never allow more than there. An entry of a source file the base does not list is taken only as far
as other entries give its places up, which is how a file that is renamed or split keeps them; anything beyond is new
and fails even though it is listed. A base with an empty list allows nothing; only a base that has no check yet, where
the list begins, is not compared. The suite needs the history of `origin/develop` and therefore runs with the heavy
suite (`tests/platform/light-consistency-inventory.md`).
"""

from __future__ import annotations

import json
import subprocess
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from tests.platform.test_subscription_kinds import SCRIPT, TOOL

BASE_REF = "origin/develop"
CHECK = SCRIPT.relative_to(TOOL.ROOT).as_posix()
Entries = Mapping[str, Mapping[str, Any]]


def growth(base: Entries | None, head: Entries) -> list[str]:
    """What the head allows beyond the base; nothing is compared when the base has no check yet (`base` is None)."""
    if base is None:
        return []
    before, after = TOOL.listed(base), TOOL.listed(head)
    problems = [
        f"{source}: {shape} {count}, {before[source][shape]} at the base"
        for source, shapes in sorted(after.items())
        if source in before
        for shape, count in sorted(shapes.items())
        if count > before[source][shape]
    ]
    totals = [sum(lists.values(), Counter[str]()) for lists in (before, after)]
    problems += [
        f"all files: {shape} {count}, {totals[0][shape]} at the base"
        for shape, count in sorted(totals[1].items())
        if count > totals[0][shape]
    ]
    return problems


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)


def base_entries(root: Path, ref: str = BASE_REF) -> dict[str, dict[str, Any]] | None:
    """The allow-list at the merge base of `ref` and HEAD: empty once every place is repaired, None before the check
    (`CHECK`) reached the base."""
    found = _git(root, "merge-base", ref, "HEAD")
    if found.returncode != 0:
        pytest.fail(f"git merge-base {ref} HEAD failed: {found.stderr.strip()} (fetch {ref} first)")
    commit = found.stdout.strip()
    if not _git(root, "ls-tree", "--name-only", commit, "--", CHECK).stdout.strip():
        return None
    tree = f"{commit}:{TOOL.ALLOW_LIST}"
    names = [name for name in _git(root, "ls-tree", "-r", "--name-only", tree).stdout.split() if name.endswith(".json")]
    return {name: json.loads(_git(root, "show", f"{tree}/{name}").stdout) for name in names}


def test_the_allow_list_only_shrinks() -> None:
    assert growth(base_entries(TOOL.ROOT), TOOL.load_allow_list()) == [], (
        "the list allows a new place that treats one subscription kind apart (ADR-3383): "
        "take what differs from the registry"
    )


def allowed(source: str, **found: int) -> dict[str, dict[str, Any]]:
    return {f"part-a/{TOOL.entry_name(source)}": {"source": source, "why": "w", "found": found}}


def test_the_growth_check_finds_every_raise() -> None:
    base = {**allowed("a.py", kind=2), **allowed("b.py", alias=1)}
    assert growth(None, base) == []
    # the list is empty: every new exception fails
    assert growth({}, {}) == []
    assert growth({}, allowed("a.py", kind=1)) == ["all files: kind 1, 0 at the base"]
    assert growth(base, base) == []
    assert growth(base, allowed("a.py", kind=1)) == []
    # a raised entry, also when another one gives as much up, and a new shape in a listed file
    raised = {**allowed("a.py", kind=1), **allowed("b.py", alias=1, kind=1)}
    assert growth(base, raised) == ["b.py: kind 1, 0 at the base"]
    # a renamed and a split file keep their places
    assert growth(base, {**allowed("c.py", kind=2), **allowed("b.py", alias=1)}) == []
    assert growth(base, {**allowed("a.py", kind=1), **allowed("c.py", kind=1, alias=1)}) == []
    # a new file with a new place
    assert growth(base, {**base, **allowed("c.py", kind=1)}) == ["all files: kind 3, 2 at the base"]


def test_the_base_is_read_from_git(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "-q", "-b", "develop")
    git("config", "user.email", "guard@example.invalid")
    git("config", "user.name", "guard")
    git("commit", "-q", "--allow-empty", "-m", "before the list")
    git("update-ref", "refs/remotes/origin/develop", "HEAD")
    assert base_entries(tmp_path) is None
    (tmp_path / CHECK).parent.mkdir()
    (tmp_path / CHECK).write_text("", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "the check, nothing listed")
    git("update-ref", "refs/remotes/origin/develop", "HEAD")
    assert base_entries(tmp_path) == {}
    entry = {"source": "a.py", "why": "w", "found": {"kind": 1}}
    TOOL.write_entry(tmp_path / TOOL.ALLOW_LIST / "part-a" / "a.py.json", entry)
    (tmp_path / TOOL.ALLOW_LIST / "notes.txt").write_text("no entry", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "the list")
    git("update-ref", "refs/remotes/origin/develop", "HEAD")
    assert base_entries(tmp_path) == {"part-a/a.py.json": entry}
    with pytest.raises(pytest.fail.Exception, match="fetch origin/elsewhere first"):
        base_entries(tmp_path, "origin/elsewhere")
