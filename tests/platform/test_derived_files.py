"""The derived files of `DERIVED_FILES` are computed when needed and never committed (07-testing.md section 4).

A committed derived file, such as the former `contracts/VERSION`, is rewritten by every pull request that changes its
inputs; after each merge every other such pull request then conflicts in that file although the changes themselves
do not touch each other. A new derived file is added to `DERIVED_FILES` together with the code that computes it.

The check looks at the file system, not at `git`: the tests also run in checkouts without a `.git` directory.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

DERIVED_FILES: dict[str, str] = {
    "contracts/VERSION": "scripts/contracts_version.py",
}
"""Path relative to the repository root -> the code that computes its value."""


def present(root: Path, names: Iterable[str]) -> list[str]:
    """The names of `names` that exist below `root`, in the given order."""
    return [name for name in names if (root / name).exists()]


def test_no_derived_file_is_present() -> None:
    found = present(REPO_ROOT, DERIVED_FILES)
    assert found == [], "; ".join(
        f"{name} is derived: computed by {DERIVED_FILES[name]}; delete the file, never commit it" for name in found
    )


def test_present_reports_only_existing_files(tmp_path: Path) -> None:
    (tmp_path / "contracts").mkdir()
    (tmp_path / "contracts" / "VERSION").write_text("x\n")
    assert present(tmp_path, ["contracts/VERSION", "contracts/OTHER"]) == ["contracts/VERSION"]
    assert present(tmp_path / "contracts", ["contracts/VERSION"]) == []
