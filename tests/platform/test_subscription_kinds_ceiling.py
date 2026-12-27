"""ADR-3383: the allow-list of places that treat one subscription kind apart from the others only shrinks.

`make platform-lint` keeps `tests/platform/subscription_kinds/` equal to what `scripts/subscription_kinds.py` finds.
This suite compares it with the list at the merge base of `origin/develop` and HEAD: no place may stand there more
often than before, so a new one fails even when it is listed. The count is taken over all owners and files, so a
source file that moves, or an entry that changes its owner, keeps it. A place in a renamed function is a new one: it is
repaired with the rename. Nothing is compared before the list reached the base. The suite needs the history of
`origin/develop` and therefore runs with the heavy suite (`tests/platform/light-consistency-inventory.md`).
"""

from __future__ import annotations

import json
import subprocess
from collections import Counter
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from tests.platform.test_subscription_kinds import TOOL

BASE_REF = "origin/develop"
Entries = Mapping[str, Mapping[str, Any]]


def places(entries: Entries) -> Counter[str]:
    """How often each place stands in the list, whatever the owner and the source file."""
    counts: Counter[str] = Counter()
    for entry in entries.values():
        counts.update(entry["found"])
    return counts


def growth(base: Entries, head: Entries) -> list[str]:
    """What the head lists more often than the base."""
    if not base:
        return []
    before = places(base)
    return [f"{key} ({before[key]}, {count})" for key, count in sorted(places(head).items()) if count > before[key]]


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)


def base_entries(root: Path, ref: str = BASE_REF) -> dict[str, dict[str, Any]]:
    """The allow-list at the merge base of `ref` and HEAD; empty before it reached the base."""
    found = _git(root, "merge-base", ref, "HEAD")
    if found.returncode != 0:
        pytest.fail(f"git merge-base {ref} HEAD failed: {found.stderr.strip()} (fetch {ref} first)")
    tree = f"{found.stdout.strip()}:{TOOL.ALLOW_LIST}"
    names = [name for name in _git(root, "ls-tree", "-r", "--name-only", tree).stdout.split() if name.endswith(".json")]
    return {name: json.loads(_git(root, "show", f"{tree}/{name}").stdout) for name in names}


def test_the_allow_list_only_shrinks() -> None:
    assert growth(base_entries(TOOL.ROOT), TOOL.load_allow_list()) == [], (
        "a place that treats one subscription kind apart was added (ADR-3383): take what differs from the registry"
    )


def test_the_growth_check_finds_every_new_place() -> None:
    base = {"part-a/x.json": {"found": {"k": 2}}, "part-b/x.json": {"found": {"l": 1}}}
    assert growth({}, base) == []
    assert growth(base, base) == []
    assert growth(base, {"part-a/x.json": {"found": {"k": 1}}}) == []
    # another owner and another source file
    assert growth(base, {"part-c/y.json": {"found": {"k": 2, "l": 1}}}) == []
    grown = {**base, "part-c/y.json": {"found": {"k": 1, "n": 1}}}
    assert growth(base, grown) == ["k (2, 3)", "n (0, 1)"]


def test_the_base_is_read_from_git(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "-q", "-b", "develop")
    git("config", "user.email", "guard@example.invalid")
    git("config", "user.name", "guard")
    git("commit", "-q", "--allow-empty", "-m", "before the list")
    git("update-ref", "refs/remotes/origin/develop", "HEAD")
    assert base_entries(tmp_path) == {}
    entry = {"source": "a.py", "why": "w", "found": {"k": 1}}
    TOOL.write_entry(tmp_path / TOOL.ALLOW_LIST / "part-a" / "a.py.json", entry)
    (tmp_path / TOOL.ALLOW_LIST / "notes.txt").write_text("no entry", encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "the list")
    git("update-ref", "refs/remotes/origin/develop", "HEAD")
    assert base_entries(tmp_path) == {"part-a/a.py.json": entry}
    with pytest.raises(pytest.fail.Exception, match="fetch origin/elsewhere first"):
        base_entries(tmp_path, "origin/elsewhere")
