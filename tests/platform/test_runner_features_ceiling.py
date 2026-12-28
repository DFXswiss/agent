"""E-78: the list of features that make one runner device different from another only shrinks.

`test_runner_features.py` keeps `runner_features/device_local.json` equal to the code. This suite compares its open
deviations (`runner_device`) with the file at the merge base of `origin/develop` and HEAD: none may be added, listed or
not. Nothing is compared before the file reached the base. The suite needs the history of `origin/develop` and therefore
runs with the heavy suite (`tests/platform/light-consistency-inventory.md`).
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from tests.platform import test_runner_features as guard

BASE_REF = "origin/develop"


def added(base: Mapping[str, Any] | None, head: Mapping[str, Any]) -> list[str]:
    """The deviations of the head the base does not have; none before the list reached the base."""
    return [] if base is None else sorted(set(head["runner_device"]) - set(base["runner_device"]))


def _git(root: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=False)


def base_document(root: Path, ref: str = BASE_REF) -> dict[str, Any] | None:
    """The list at the merge base of `ref` and HEAD, None while the base has none."""
    found = _git(root, "merge-base", ref, "HEAD")
    if found.returncode != 0:
        pytest.fail(f"git merge-base {ref} HEAD failed: {found.stderr.strip()} (fetch {ref} first)")
    base, name = found.stdout.strip(), guard.ALLOW_LIST.relative_to(guard.ROOT).as_posix()
    if not _git(root, "ls-tree", "--name-only", base, "--", name).stdout.strip():
        return None
    document: dict[str, Any] = json.loads(_git(root, "show", f"{base}:{name}").stdout)
    return document


def test_no_device_local_feature_is_added() -> None:
    assert added(base_document(guard.ROOT), guard.load()) == [], (
        "a further feature makes one runner device different from another (KONZEPT E-78): it goes to the hub, the "
        "central executor or a VM any device can run"
    )


def test_the_comparison_finds_every_addition() -> None:
    base: dict[str, Any] = {"runner_device": {"a": {}, "b": {}}}
    assert added(None, base) == []
    assert added(base, base) == []
    assert added(base, {"runner_device": {"a": {}}}) == []
    assert added(base, {"runner_device": {"a": {}, "c": {}}}) == ["c"]


def test_the_base_is_read_from_git(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        subprocess.run(["git", "-C", str(tmp_path), *args], check=True, capture_output=True)

    git("init", "-q", "-b", "develop")
    git("config", "user.email", "guard@example.invalid")
    git("config", "user.name", "guard")
    git("commit", "-q", "--allow-empty", "-m", "before the list")
    git("update-ref", "refs/remotes/origin/develop", "HEAD")
    assert base_document(tmp_path) is None
    path = tmp_path / guard.ALLOW_LIST.relative_to(guard.ROOT)
    path.parent.mkdir(parents=True)
    path.write_text('{"runner_device": {"a": {}}}', encoding="utf-8")
    git("add", "-A")
    git("commit", "-q", "-m", "the list")
    git("update-ref", "refs/remotes/origin/develop", "HEAD")
    assert base_document(tmp_path) == {"runner_device": {"a": {}}}
    with pytest.raises(pytest.fail.Exception, match="fetch origin/elsewhere first"):
        base_document(tmp_path, "origin/elsewhere")
