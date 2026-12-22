"""A raise file is never removed or renamed (KONZEPT E-89, ADR-1299 amendment of 2026-12-22).

Version N of the runner is the first N raises in merge order, so a raise that leaves the release would give a released
number another meaning. Against the merge base with `origin/develop`: every raise file there is still a raise file here
or was frozen into `agent_hub.device.runner_version.RAISES` under its name, and the runner version did not fall. The set
only grows: a revert keeps the raise file it would remove. It reads the history of `origin/develop`, like
`tests/platform/test_legacy_untouched.py`, and so runs in the suite that fetches it, not in the light check.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from agent_hub.device import runner_version

REPO_ROOT = Path(__file__).resolve().parents[2]
BASE_REF = "origin/develop"
HUB_FILE = "src/agent_hub/device/runner_version.py"
HUB_DIR = f"src/agent_hub/{runner_version.RAISES_DIR}"
FROZEN_ENTRY = re.compile(r"^ {4}([1-9][0-9]*): Raise\(", re.MULTILINE)
"""A frozen raise of `RAISES` in the source of `runner_version.py`."""


@dataclass(frozen=True)
class Raises:
    """The raises of one tree: the names of its raise files and the highest frozen version."""

    files: frozenset[str]
    frozen: int

    @property
    def version(self) -> int:
        return self.frozen + len(self.files)


def git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        pytest.fail(f"git {' '.join(args)} failed: {done.stderr.strip()} (fetch {BASE_REF} first)")
    return done.stdout


def raises_at(root: Path, commit: str) -> Raises:
    """The raises of `commit`: the JSON files of the hub's raise directory and the highest frozen version."""
    listed = git(root, "ls-tree", "--name-only", f"{commit}:{HUB_DIR}") if _has(root, commit, HUB_DIR) else ""
    source = git(root, "show", f"{commit}:{HUB_FILE}")
    frozen = max(int(number) for number in FROZEN_ENTRY.findall(source))
    return Raises(frozenset(name for name in listed.splitlines() if name.endswith(".json")), frozen)


def _has(root: Path, commit: str, path: str) -> bool:
    return subprocess.run(["git", "-C", str(root), "cat-file", "-e", f"{commit}:{path}"], check=False).returncode == 0


def lost(base: Raises, now: Raises, frozen_names: frozenset[str]) -> list[str]:
    """What the change lost against `base`: a raise file that is neither a raise file nor a frozen raise any more, and
    a runner version below the base's."""
    found = [
        f"{name} was removed or renamed"
        for name in sorted(base.files - now.files)
        if name.removesuffix(".json") not in frozen_names
    ]
    if now.version < base.version:
        found.append(f"the runner version fell from {base.version} to {now.version}")
    return found


def test_no_raise_file_leaves_the_release() -> None:
    base = git(REPO_ROOT, "merge-base", BASE_REF, "HEAD").strip()
    now = Raises(frozenset(runner_version.raise_files()), runner_version.FROZEN_VERSION)
    names = frozenset(found.adr for found in runner_version.RAISES.values())
    assert lost(raises_at(REPO_ROOT, base), now, names) == []


def test_the_history_reads_the_raises_of_a_commit(tmp_path: Path) -> None:
    """`raises_at` on a repository of its own: before the directory existed, with two files, and after a freeze."""
    root = tmp_path / "repo"
    (root / HUB_DIR).mkdir(parents=True)
    git(tmp_path, "init", "-q", str(root))
    source = root / HUB_FILE
    source.parent.mkdir(parents=True)
    source.write_text("RAISES = {\n    2: Raise(\n    11: Raise(\n}\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "frozen")
    first = git(root, "rev-parse", "HEAD").strip()
    (root / HUB_DIR / "ADR-1965.json").write_text("{}", encoding="utf-8")
    (root / HUB_DIR / "PR-2059.json").write_text("{}", encoding="utf-8")
    (root / HUB_DIR / "README.md").write_text("x", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "-c", "user.email=t@example.invalid", "-c", "user.name=t", "commit", "-qm", "two raises")
    second = git(root, "rev-parse", "HEAD").strip()
    assert raises_at(root, first) == Raises(frozenset(), 11)
    assert raises_at(root, second) == Raises(frozenset({"ADR-1965.json", "PR-2059.json"}), 11)
    assert raises_at(root, second).version == 13
    with pytest.raises(pytest.fail.Exception, match="fetch origin/develop first"):
        git(root, "show", "nothing:here")


def test_a_lost_raise_is_named() -> None:
    base = Raises(frozenset({"ADR-1965.json", "PR-2059.json"}), 11)
    assert lost(base, base, frozenset()) == []
    assert lost(base, Raises(frozenset({"ADR-1965.json", "PR-2059.json", "ADR-2100.json"}), 11), frozenset()) == []
    # a revert that removes a raise file, and a rename
    assert lost(base, Raises(frozenset({"ADR-1965.json"}), 11), frozenset()) == [
        "PR-2059.json was removed or renamed",
        "the runner version fell from 13 to 12",
    ]
    assert lost(base, Raises(frozenset({"ADR-1965.json", "PR-2060.json"}), 11), frozenset()) == [
        "PR-2059.json was removed or renamed"
    ]
    # the freeze of the pull request that raises the minimum: both files move into `RAISES` as 12 and 13
    assert lost(base, Raises(frozenset(), 13), frozenset({"ADR-1965", "PR-2059"})) == []
