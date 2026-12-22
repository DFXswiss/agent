"""The guard of the runner raises, `scripts/runner_raises.py` (KONZEPT E-89, ADR-1299 amendment of 2026-12-22).

`scripts/light_consistency.py platform` runs the guard on this repository in the light check of every pull request and
release head; these tests run it on throwaway repositories: develop merges a raise A of the kind `rule` and then a raise
V of the kind `vm`, and a change freezes them. A removal, a fall of the version, a freeze out of merge order, a partial
freeze that leaves an older file, a freeze with another kind or reason and a rewritten file are findings; the freeze of
both in merge order passes. A bad freeze that reached develop fails every later check through develop's history.
"""

from __future__ import annotations

import importlib.util
import json
import runpy
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("runner_raises", REPO_ROOT / "scripts" / "runner_raises.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # the module's dataclasses look themselves up there
    spec.loader.exec_module(module)
    return module


GUARD = load()
OLD = {number: ("ADR-1000", "RULE", f"a runner of version {number - 1} misses a notice") for number in range(2, 12)}
A = ("ADR-1965", "rule", "a runner of version 11 drops the notices of the kind A")
V = ("PR-2059", "vm", "a runner of version 12 starts a VM without the order V")


def source(frozen: dict[int, tuple[str, str, str]]) -> str:
    """`runner_version.py` with `frozen`; a kind written in capitals is the name `VM` or `RULE`."""
    lines = [
        f"    {number}: Raise({adr!r}, {kind if kind.isupper() else repr(kind)}, {reason!r}),"
        for number, (adr, kind, reason) in sorted(frozen.items())
    ]
    return "VM = 'vm'\nRULE = 'rule'\nRAISES: dict[int, Raise] = {\n" + "\n".join(lines) + "\n}\n"


def git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(root), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def write(root: Path, frozen: dict[int, tuple[str, str, str]], files: dict[str, tuple[str, str, str]]) -> None:
    hub = root / GUARD.HUB_DIR
    hub.mkdir(parents=True, exist_ok=True)
    (hub / "README.md").write_text("raises\n", encoding="utf-8")
    for path in hub.glob("*.json"):
        path.unlink()
    for name, (_adr, kind, reason) in files.items():
        (hub / name).write_text(json.dumps({"kind": kind, "reason": reason}), encoding="utf-8")
    (root / GUARD.HUB_FILE).parent.mkdir(parents=True, exist_ok=True)
    (root / GUARD.HUB_FILE).write_text(source(frozen), encoding="utf-8")


def commit(root: Path, message: str) -> str:
    git(root, "add", "-A")
    git(root, "commit", "-qm", message)
    return git(root, "rev-parse", "HEAD")


def merge(
    root: Path, branch: str, frozen: dict[int, tuple[str, str, str]], files: dict[str, tuple[str, str, str]]
) -> None:
    """Develop merges `branch`, which leaves the raises `frozen` and `files`, with a merge commit."""
    git(root, "checkout", "-q", "-b", branch, "develop")
    write(root, frozen, files)
    commit(root, branch)
    git(root, "checkout", "-q", "develop")
    git(root, "merge", "--no-ff", "-q", "-m", f"Merge {branch}.", branch)
    git(root, "update-ref", "refs/remotes/origin/develop", "HEAD")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """Develop with the frozen raises 2 to 11 and the rule's README, then A, then V merged."""
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "develop")
    (root / GUARD.HUB_FILE).parent.mkdir(parents=True)
    (root / GUARD.HUB_FILE).write_text(source(OLD), encoding="utf-8")
    commit(root, "before the rule")
    write(root, OLD, {})
    commit(root, "the rule")
    git(root, "update-ref", "refs/remotes/origin/develop", "HEAD")
    merge(root, "a", OLD, {"ADR-1965.json": A})
    merge(root, "v", OLD, {"ADR-1965.json": A, "PR-2059.json": V})
    git(root, "checkout", "-q", "-b", "change", "develop")
    return root


def findings(root: Path, frozen: dict[int, tuple[str, str, str]], files: dict[str, tuple[str, str, str]]) -> list[str]:
    write(root, frozen, files)
    base = GUARD.raises_at(root, git(root, "merge-base", GUARD.BASE_REF, "HEAD"))
    result: list[str] = GUARD.check(base, GUARD.raises_here(root), GUARD.merge_order(root))
    return result


def test_the_guard_reads_the_raises_and_their_merge_order(repo: Path) -> None:
    assert GUARD.merge_order(repo) == ["ADR-1965.json", "PR-2059.json"]
    found = GUARD.raises_at(repo, "develop")
    assert found.files == {"ADR-1965.json": A, "PR-2059.json": V}
    assert found.frozen[11] == ("ADR-1000", "rule", "a runner of version 10 misses a notice")
    assert found.version == 13
    assert GUARD.history(repo) == []


def test_an_unchanged_tree_and_a_new_raise_file_pass(repo: Path) -> None:
    assert findings(repo, OLD, {"ADR-1965.json": A, "PR-2059.json": V}) == []
    new = ("ADR-2100", "rule", "a runner of version 13 drops a hint")
    assert findings(repo, OLD, {"ADR-1965.json": A, "PR-2059.json": V, "ADR-2100.json": new}) == []


def test_the_freeze_of_both_in_merge_order_passes(repo: Path) -> None:
    assert findings(repo, {**OLD, 12: A, 13: V}, {}) == []
    assert findings(repo, {**OLD, 12: A}, {"PR-2059.json": V}) == []  # freezing the oldest one alone is in order


def test_a_removal_is_a_finding(repo: Path) -> None:
    assert findings(repo, OLD, {"ADR-1965.json": A}) == [
        "PR-2059.json was removed or renamed without being frozen under its name, kind and reason",
        "the runner version fell from 13 to 12",
    ]
    renamed = {"ADR-1965.json": A, "PR-2060.json": ("PR-2060", *V[1:])}
    assert findings(repo, OLD, renamed) == [
        "PR-2059.json was removed or renamed without being frozen under its name, kind and reason"
    ]


def test_a_fall_of_the_version_is_a_finding(repo: Path) -> None:
    """A freeze that forgets to delete nothing but also numbers nothing: the version falls by the file it lost."""
    assert "the runner version fell from 13 to 11" in findings(repo, OLD, {})


def test_a_freeze_out_of_merge_order_is_a_finding(repo: Path) -> None:
    """The review's case: V frozen as 12 while A stays a file - released runner 12 carried only A."""
    assert findings(repo, {**OLD, 12: V}, {"ADR-1965.json": A}) == [
        "the raises frozen as [12] must be the oldest raise files of the base in merge order with their kind"
        " and reason: ['ADR-1965']"
    ]
    assert findings(repo, {**OLD, 12: V, 13: A}, {}) == [
        "the raises frozen as [12, 13] must be the oldest raise files of the base in merge order with their kind"
        " and reason: ['ADR-1965', 'PR-2059']"
    ]


def test_a_partial_freeze_that_leaves_an_older_file_is_a_finding(repo: Path) -> None:
    """V frozen while A is deleted without being frozen: the number of V is right, A is lost."""
    assert findings(repo, {**OLD, 12: V}, {}) == [
        "the raises frozen as [12] must be the oldest raise files of the base in merge order with their kind"
        " and reason: ['ADR-1965']",
        "ADR-1965.json was removed or renamed without being frozen under its name, kind and reason",
        "the runner version fell from 13 to 12",
    ]


def test_a_freeze_with_another_kind_or_reason_is_a_finding(repo: Path) -> None:
    other_kind = ("ADR-1965", "vm", A[2])
    other_reason = ("ADR-1965", "rule", "another reason")
    for frozen in (other_kind, other_reason):
        assert findings(repo, {**OLD, 12: frozen, 13: V}, {}) == [
            "the raises frozen as [12, 13] must be the oldest raise files of the base in merge order with their kind"
            " and reason: ['ADR-1965', 'PR-2059']",
            "ADR-1965.json was removed or renamed without being frozen under its name, kind and reason",
        ]


def test_a_gap_a_changed_frozen_raise_and_a_rewritten_file_are_findings(repo: Path) -> None:
    assert findings(repo, {**OLD, 13: A}, {"PR-2059.json": V}) == [
        "the newly frozen raises [13] do not continue 11 without a gap"
    ]
    assert findings(repo, {**OLD, 11: ("ADR-1000", "VM", "changed")}, {"ADR-1965.json": A, "PR-2059.json": V}) == [
        "the frozen raise 11 (ADR-1000) changed or was removed"
    ]
    assert findings(repo, OLD, {"ADR-1965.json": A, "PR-2059.json": ("PR-2059", "rule", V[2])}) == [
        "PR-2059.json was rewritten: a merged raise file is never changed"
    ]


def test_a_bad_freeze_on_develop_fails_through_its_history(repo: Path) -> None:
    merge(repo, "bad", {**OLD, 12: V}, {"ADR-1965.json": A})
    found = GUARD.history(repo)
    assert len(found) == 1
    assert found[0].startswith("develop ")
    assert found[0].endswith(
        "must be the oldest raise files of the base in merge order with their kind and reason: ['ADR-1965']"
    )


def test_main_checks_the_tree_against_its_base_and_develop(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(repo, OLD, {"ADR-1965.json": A, "PR-2059.json": V})
    assert GUARD.main([], root=repo) == 0
    assert capsys.readouterr().out == "runner version 13\n"
    write(repo, OLD, {"ADR-1965.json": A})
    assert GUARD.main([], root=repo) == 1
    assert "the runner version fell from 13 to 12" in capsys.readouterr().out


def test_main_without_history_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "plain"
    root.mkdir()
    git(root, "init", "-q")
    assert GUARD.main([], root=root) == 2
    assert "fetch origin/develop first" in capsys.readouterr().out


def test_main_fetches_develop_unshallowing_a_shallow_checkout(repo: Path, tmp_path: Path) -> None:
    """The light check's checkout is shallow: `--fetch` completes the history from `origin` and passes."""
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", "--depth=1", "--branch=change", f"file://{repo}", str(clone)], check=True)
    assert git(clone, "rev-parse", "--is-shallow-repository") == "true"
    assert GUARD.main(["--fetch"], root=clone) == 0
    assert git(clone, "rev-parse", "--is-shallow-repository") == "false"


def test_a_commit_before_the_rule_holds_no_raise_file_and_no_history(repo: Path) -> None:
    before = git(repo, "rev-list", "--max-parents=0", "HEAD")
    assert GUARD.raises_at(repo, before).files == {}
    git(repo, "update-ref", "refs/remotes/origin/develop", before)
    assert GUARD.history(repo) == []  # develop keeps the former rule: nothing of its history to check


def test_main_fetches_develop_into_a_full_clone(repo: Path, tmp_path: Path) -> None:
    clone = tmp_path / "full"
    subprocess.run(["git", "clone", "-q", "--branch=change", f"file://{repo}", str(clone)], check=True)
    assert GUARD.main(["--fetch"], root=clone) == 0


def test_the_script_runs_as_a_program(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["runner_raises.py", "--help"])
    with pytest.raises(SystemExit) as exit_:
        runpy.run_path(str(REPO_ROOT / "scripts" / "runner_raises.py"), run_name="__main__")
    assert exit_.value.code == 0


def test_the_source_of_runner_version_is_read_strictly() -> None:
    with pytest.raises(ValueError, match="holds no RAISES"):
        GUARD.frozen_of("RAISES = 1\n")
    with pytest.raises(ValueError, match="holds no RAISES"):
        GUARD.frozen_of("RAISES: dict[int, Raise] = dict()\n")
    with pytest.raises(ValueError, match="whole numbers only"):
        GUARD.frozen_of("RAISES: dict[int, Raise] = {'2': Raise('ADR-1', VM, 'x')}\n")
    with pytest.raises(ValueError, match="Raise"):
        GUARD.frozen_of("RAISES: dict[int, Raise] = {2: Raise('ADR-1', VM)}\n")
    real = GUARD.frozen_of((REPO_ROOT / GUARD.HUB_FILE).read_text(encoding="utf-8"))
    assert sorted(real) == list(range(2, 12))
    assert real[6] == (
        "ADR-1836",
        "vm",
        "a runner of version 5 ignores work_max_cpus and starts a work VM above the cap",
    )
