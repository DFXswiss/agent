"""ADR-3383: the allow-list of places that treat one subscription kind apart from the others only shrinks.

`scripts/subscription_kinds.py`, part of `make platform-lint`, compares the list in `tests/platform/subscription_kinds/`
with the one at the merge base of `origin/develop` and HEAD (`growth`): an entry may never allow more than there. An
entry of a source file the base does not list is taken only as far as other entries give its places up, which is how a
file that is renamed or split keeps them; anything beyond is new and fails even though it is listed. A base with an
empty list allows nothing; only a base that has no check yet, where the list begins, is not compared. The lint goes on
without a merge base and says so; this suite fails then. It needs the history of `origin/develop` and therefore runs
with the heavy suite (`tests/platform/light-consistency-inventory.md`).
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from tests.platform.test_subscription_kinds import TOOL


def test_the_allow_list_only_shrinks() -> None:
    base = TOOL.merge_base(TOOL.ROOT)
    assert base is not None, f"git merge-base {TOOL.BASE_REF} HEAD failed (fetch {TOOL.BASE_REF} first)"
    assert TOOL.raised(TOOL.ROOT, base, TOOL.load_allow_list()) == [], (
        "the list allows a new place that treats one subscription kind apart (ADR-3383): "
        "take what differs from the registry"
    )


def allowed(source: str, **found: int) -> dict[str, dict[str, Any]]:
    return {f"part-a/{TOOL.entry_name(source)}": {"source": source, "why": "w", "found": found}}


def test_the_growth_check_finds_every_raise() -> None:
    growth = TOOL.growth
    base = {**allowed("a.py", kind=2), **allowed("b.py", alias=1)}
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

    def problems() -> list[str]:
        git("add", "-A")
        git("commit", "-q", "--allow-empty", "-m", "a state")
        found: list[str] = TOOL.raised(tmp_path, "HEAD", allowed("a.py", kind=2))
        return found

    git("init", "-q", "-b", "develop")
    git("config", "user.email", "guard@example.invalid")
    git("config", "user.name", "guard")
    assert problems() == []
    (tmp_path / TOOL.CHECK).parent.mkdir()
    (tmp_path / TOOL.CHECK).write_text("", encoding="utf-8")
    assert problems() == ["all files: kind 2, 0 at the base"]
    TOOL.write_entry(
        tmp_path / TOOL.ALLOW_LIST / "part-a" / "a.py.json", {"source": "a.py", "why": "w", "found": {"kind": 1}}
    )
    (tmp_path / TOOL.ALLOW_LIST / "notes.md").write_text("no entry", encoding="utf-8")
    assert problems() == ["a.py: kind 2, 1 at the base", "all files: kind 2, 1 at the base"]
