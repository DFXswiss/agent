"""The guard of the runner raises, `scripts/runner_raises.py` (KONZEPT E-89, ADR-1299 amendment of 2026-12-22).

`scripts/light_consistency.py platform` runs the guard on this repository in the light check of every pull request and
release head; these tests run it on throwaway repositories: develop merges a raise A of the kind `rule` and then a raise
V of the kind `vm`, and a change freezes them. A removal, a fall of the version, a freeze out of merge order, a partial
freeze, a freeze with another kind or reason, a rewritten file and a reused name are findings; the freeze in merge order
passes. A slip on develop fails every later check until a repair restores the state. In a partial clone the guard
starts a bounded number of fetches, whatever the length of develop's history.
"""

from __future__ import annotations

import importlib.util
import json
import os
import runpy
import subprocess
import sys
from collections.abc import Callable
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
Raise = tuple[str, str, str]
OLD = {number: ("ADR-1000", "RULE", f"a runner of version {number - 1} misses a notice") for number in range(2, 12)}
A = ("ADR-1965", "rule", "a runner of version 11 drops the notices of the kind A")
V = ("PR-2059", "vm", "a runner of version 12 starts a VM without the order V")
B = ("PR-2070", "rule", "a runner of version 13 drops the hint B")
FILE_A, FILE_V, FILE_B = "ADR-1965.json", "PR-2059.json", "PR-2070.json"


def source(frozen: dict[int, Raise], comment: str = "") -> str:
    """`runner_version.py` with `frozen`; a kind written in capitals is the name `VM` or `RULE`."""
    lines = [
        f"    {number}: Raise({adr!r}, {kind if kind.isupper() else repr(kind)}, {reason!r}),"
        for number, (adr, kind, reason) in sorted(frozen.items())
    ]
    return f"# {comment}\nVM = 'vm'\nRULE = 'rule'\nRAISES: dict[int, Raise] = {{\n" + "\n".join(lines) + "\n}\n"


def git(root: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", "-C", str(root), "-c", "user.email=t@example.invalid", "-c", "user.name=t", *args],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def write(root: Path, frozen: dict[int, Raise], files: dict[str, Raise], comment: str = "") -> None:
    hub = root / GUARD.HUB_DIR
    hub.mkdir(parents=True, exist_ok=True)
    (hub / "README.md").write_text("raises\n", encoding="utf-8")
    for path in hub.glob("*.json"):
        path.unlink()
    for name, (_adr, kind, reason) in files.items():
        (hub / name).write_text(json.dumps({"kind": kind, "reason": reason}), encoding="utf-8")
    (root / GUARD.HUB_FILE).parent.mkdir(parents=True, exist_ok=True)
    (root / GUARD.HUB_FILE).write_text(source(frozen, comment), encoding="utf-8")


def commit(root: Path, message: str) -> str:
    git(root, "add", "-A")
    git(root, "commit", "-qm", message)
    return git(root, "rev-parse", "HEAD")


def merge(root: Path, branch: str, frozen: dict[int, Raise], files: dict[str, Raise], comment: str = "") -> None:
    """Develop merges `branch`, which leaves the raises `frozen` and `files`; the change branch starts on it again."""
    git(root, "checkout", "-q", "-b", branch, "develop")
    write(root, frozen, files, comment)
    commit(root, branch)
    git(root, "checkout", "-q", "develop")
    git(root, "merge", "--no-ff", "-q", "-m", f"Merge {branch}.", branch)
    git(root, "update-ref", "refs/remotes/origin/develop", "HEAD")
    git(root, "checkout", "-q", "-B", "change", "develop")


def build(root: Path, touches: int = 0) -> Path:
    """Develop with the frozen raises 2 to 11 and the rule's README, then A and V merged; `touches` more merges change
    only a comment of `runner_version.py`."""
    root.mkdir()
    git(root, "init", "-q", "-b", "develop")
    git(root, "config", "uploadpack.allowFilter", "true")
    git(root, "config", "uploadpack.allowAnySHA1InWant", "true")
    (root / GUARD.HUB_FILE).parent.mkdir(parents=True)
    (root / GUARD.HUB_FILE).write_text(source(OLD), encoding="utf-8")
    commit(root, "before the rule")
    write(root, OLD, {})
    commit(root, "the rule")
    git(root, "update-ref", "refs/remotes/origin/develop", "HEAD")
    git(root, "checkout", "-q", "-b", "change")
    merge(root, "a", OLD, {FILE_A: A})
    merge(root, "v", OLD, {FILE_A: A, FILE_V: V})
    for index in range(touches):
        merge(root, f"touch{index}", OLD, {FILE_A: A, FILE_V: V}, comment=f"touch {index}")
    return root


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    return build(tmp_path / "repo")


def findings(root: Path, frozen: dict[int, Raise], files: dict[str, Raise]) -> list[str]:
    write(root, frozen, files)
    result: list[str] = GUARD.run_check(root)
    return result


def test_the_guard_reads_the_merge_order_from_trees(repo: Path) -> None:
    assert [added.name for added in GUARD.merge_order(repo, "develop")] == [FILE_A, FILE_V]
    assert GUARD.base_files(repo, "develop") == {FILE_A, FILE_V}
    before = git(repo, "rev-list", "--max-parents=0", "HEAD")
    assert GUARD.base_files(repo, before) == set()
    assert GUARD.merge_order(repo, before) == []


def test_an_unchanged_tree_and_a_new_raise_file_pass(repo: Path) -> None:
    assert findings(repo, OLD, {FILE_A: A, FILE_V: V}) == []
    assert findings(repo, OLD, {FILE_A: A, FILE_V: V, FILE_B: B}) == []


def test_the_freeze_in_merge_order_passes(repo: Path) -> None:
    assert findings(repo, {**OLD, 12: A, 13: V}, {}) == []
    assert findings(repo, {**OLD, 12: A}, {FILE_V: V}) == []  # freezing the oldest one alone is in order


def test_a_removal_and_a_rename_are_findings(repo: Path) -> None:
    assert findings(repo, OLD, {FILE_A: A}) == [
        "PR-2059.json was removed or renamed without being frozen in merge order",
        "the runner version fell from 13 to 12",
    ]
    assert findings(repo, OLD, {FILE_A: A, "PR-2060.json": ("PR-2060", *V[1:])}) == [
        "PR-2059.json was removed or renamed without being frozen in merge order"
    ]


def test_a_fall_of_the_version_is_a_finding(repo: Path) -> None:
    assert "the runner version fell from 13 to 11" in findings(repo, OLD, {})


def test_a_freeze_out_of_merge_order_is_a_finding(repo: Path) -> None:
    """The review's case: V frozen as 12 while A stays a file - released runner 12 carried only A."""
    assert findings(repo, {**OLD, 12: V}, {FILE_A: A}) == [
        "the frozen raise 12 must be ADR-1965.json with its kind and reason (merge order)",
        "PR-2059.json was removed or renamed without being frozen in merge order",
    ]
    assert findings(repo, {**OLD, 12: V, 13: A}, {}) == [
        "the frozen raise 12 must be ADR-1965.json with its kind and reason (merge order)",
        "the frozen raise 13 must be PR-2059.json with its kind and reason (merge order)",
    ]


def test_a_partial_freeze_is_a_finding(repo: Path) -> None:
    """V frozen while A is deleted: the number of V is right, A is lost."""
    assert findings(repo, {**OLD, 12: V}, {}) == [
        "the frozen raise 12 must be ADR-1965.json with its kind and reason (merge order)",
        "PR-2059.json was removed or renamed without being frozen in merge order",
        "the runner version fell from 13 to 12",
    ]


def test_a_freeze_with_another_kind_or_reason_is_a_finding(repo: Path) -> None:
    for frozen in (("ADR-1965", "vm", A[2]), ("ADR-1965", "rule", "another reason")):
        assert findings(repo, {**OLD, 12: frozen, 13: V}, {}) == [
            "the frozen raise 12 must be ADR-1965.json with its kind and reason (merge order)"
        ]


def test_a_gap_a_surplus_a_double_and_a_rewrite_are_findings(repo: Path) -> None:
    assert findings(repo, {**OLD, 13: A}, {FILE_V: V}) == ["the frozen raises [13] do not continue 11 without a gap"]
    assert findings(repo, {**OLD, 12: A, 13: V, 14: B}, {FILE_B: B}) == [
        "PR-2070.json reuses a raise name: a name is never used twice, take PR-<n>.json",
        "PR-2070.json is frozen as 14 and still a raise file",
    ]
    assert findings(repo, {**OLD, 12: A, 13: V, 14: B}, {FILE_A: A}) == [
        "ADR-1965.json is frozen as 12 and still a raise file",
        "the frozen raises [14] have no raise file in merge order",
    ]
    assert findings(repo, {**OLD, 12: A}, {FILE_A: A, FILE_V: V}) == [
        "ADR-1965.json is frozen as 12 and still a raise file"
    ]
    assert findings(repo, OLD, {FILE_A: A, FILE_V: ("PR-2059", "rule", V[2])}) == [
        "PR-2059.json was rewritten: a merged raise file is never changed"
    ]


def test_a_slip_on_develop_fails_every_change_until_a_repair_clears_it(repo: Path) -> None:
    merge(repo, "slip", OLD, {FILE_A: A})  # develop lost V
    assert findings(repo, OLD, {FILE_A: A}) == [
        "PR-2059.json was removed or renamed without being frozen in merge order"
    ]
    merge(repo, "repair", OLD, {FILE_A: A, FILE_V: V})  # V restored with its bytes: it counts at its last addition
    assert [added.name for added in GUARD.merge_order(repo, "develop")] == [FILE_A, FILE_V]
    assert findings(repo, OLD, {FILE_A: A, FILE_V: V}) == []  # an unrelated change passes again


def test_the_repair_itself_passes_with_the_original_bytes_only(repo: Path) -> None:
    """The repair branch, based on the slipped develop: restoring V with the bytes develop last added is no reuse;
    other bytes under the name are."""
    merge(repo, "slip", OLD, {FILE_A: A})
    assert findings(repo, OLD, {FILE_A: A, FILE_V: V}) == []
    assert findings(repo, OLD, {FILE_A: A, FILE_V: ("PR-2059", "vm", "another reason")}) == [
        "PR-2059.json reuses a raise name: a name is never used twice, take PR-<n>.json",
        "PR-2059.json was rewritten: a merged raise file is never changed",
    ]


def test_a_raise_name_is_never_used_twice(repo: Path) -> None:
    merge(repo, "freeze", {**OLD, 12: A}, {FILE_V: V})
    merge(repo, "b", {**OLD, 12: A}, {FILE_V: V, FILE_B: B})
    again = ("ADR-1965", "rule", "a new raise under an old name")
    assert findings(repo, {**OLD, 12: A}, {FILE_V: V, FILE_B: B, FILE_A: again}) == [
        "ADR-1965.json reuses a raise name: a name is never used twice, take PR-<n>.json",
        "ADR-1965.json is frozen as 12 and still a raise file",
    ]
    assert findings(repo, {**OLD, 12: A}, {FILE_V: V, FILE_B: B, "ADR-1000.json": again}) == [
        "ADR-1000.json reuses a raise name: a name is never used twice, take PR-<n>.json"
    ]
    assert findings(repo, {**OLD, 12: A, 13: V, 14: B}, {}) == []


def test_a_name_develop_added_after_the_base_is_reused(repo: Path) -> None:
    """Two changes add the same name: the second, not merged with develop, finds it in develop's history. With the same
    bytes it is a restore and passes, and the two raises are one (a reviewer sees the same name and reason twice)."""
    git(repo, "checkout", "-q", "-b", "second", "develop")
    merge(repo, "first", OLD, {FILE_A: A, FILE_V: V, FILE_B: B})
    git(repo, "checkout", "-q", "second")
    other = ("PR-2070", "rule", "a runner of version 13 drops another hint")
    assert findings(repo, OLD, {FILE_A: A, FILE_V: V, FILE_B: other}) == [
        "PR-2070.json reuses a raise name: a name is never used twice, take PR-<n>.json"
    ]
    assert findings(repo, OLD, {FILE_A: A, FILE_V: V, FILE_B: B}) == []


def test_main_checks_the_tree_against_develop(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write(repo, OLD, {FILE_A: A, FILE_V: V})
    assert GUARD.main([], root=repo) == 0
    assert capsys.readouterr().out == "runner version 13\n"
    write(repo, OLD, {FILE_A: A})
    assert GUARD.main([], root=repo) == 1
    assert "the runner version fell from 13 to 12" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("break_it", "message"),
    [
        (lambda root: (root / GUARD.HUB_FILE).write_text("RAISES = 1\n", encoding="utf-8"), "holds no RAISES"),
        (lambda root: (root / GUARD.HUB_DIR / FILE_V).write_text("no json", encoding="utf-8"), "JSONDecodeError"),
        (lambda root: (root / GUARD.HUB_FILE).unlink(), "FileNotFoundError"),
    ],
)
def test_raises_that_cannot_be_read_are_a_finding_not_missing_history(
    repo: Path, capsys: pytest.CaptureFixture[str], break_it: Callable[[Path], object], message: str
) -> None:
    """A malformed `RAISES`, a raise file that is no JSON or a missing source exits 1: a laptop's light run forgives
    only missing history (exit 2), never a broken raise."""
    write(repo, OLD, {FILE_A: A, FILE_V: V})
    break_it(repo)
    assert GUARD.main([], root=repo) == 1
    out = capsys.readouterr().out
    assert out.startswith("runner_raises: the raises cannot be read: ")
    assert message in out


def test_main_without_history_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    root = tmp_path / "plain"
    root.mkdir()
    git(root, "init", "-q")
    assert GUARD.main([], root=root) == 2
    assert "fetch origin/develop first" in capsys.readouterr().out


def fetches(trace: Path) -> int:
    return trace.read_text(encoding="utf-8").count("built-in: git fetch") if trace.exists() else 0


@pytest.mark.parametrize("touches", [0, 4])
def test_a_partial_shallow_clone_fetches_a_bounded_number_of_times(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, touches: int
) -> None:
    """The light check's checkout: shallow, then develop's history without contents. Whatever the number of develop's
    commits that touched `runner_version.py`, the guard starts two fetches: the history and one batch of blobs."""
    server = build(tmp_path / "server", touches)
    clone = tmp_path / "clone"
    url = f"file://{server}"
    subprocess.run(
        ["git", "clone", "-q", "--filter=blob:none", "--depth=1", "--branch=change", url, str(clone)], check=True
    )
    assert git(clone, "rev-parse", "--is-shallow-repository") == "true"
    write(clone, {**OLD, 12: A}, {FILE_V: V})  # a freeze: the guard reads the bytes A was added with
    trace = tmp_path / "trace"
    monkeypatch.setenv("GIT_TRACE", str(trace))
    assert GUARD.main(["--fetch"], root=clone) == 0
    assert fetches(trace) == 2
    assert git(clone, "rev-parse", "--is-shallow-repository") == "false"


def test_a_partial_clone_reads_a_blob_of_a_commit_it_has(repo: Path, tmp_path: Path) -> None:
    """The clone has the commit and its tree, not the blob: a server with a bitmap index takes every file of a commit
    the fetch names for present and leaves the blob out. A blob the server does not have stays missing history
    (exit 2)."""
    git(repo, "repack", "-adbq")
    assert list((repo / ".git/objects/pack").glob("*.bitmap"))
    clone = tmp_path / "clone"
    subprocess.run(
        ["git", "clone", "-q", "--filter=blob:none", "--no-checkout", "--branch=change", f"file://{repo}", str(clone)],
        check=True,
    )
    wanted = git(clone, "rev-parse", f"HEAD:{GUARD.HUB_FILE}")
    assert f"?{wanted}" in git(clone, "rev-list", "--objects", "--missing=print", "HEAD").split()
    assert GUARD.read_blobs(clone, [wanted]) == {wanted: source(OLD)}
    with pytest.raises(GUARD.Missing, match="not our ref"):
        GUARD.read_blobs(clone, ["1" * 40])


def test_a_full_clone_without_a_freeze_reads_no_raise_file(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A full clone: the history fetch makes it a partial one, and the one batch reads the base's source alone."""
    clone = tmp_path / "full"
    subprocess.run(["git", "clone", "-q", "--branch=change", f"file://{repo}", str(clone)], check=True)
    trace = tmp_path / "trace"
    monkeypatch.setenv("GIT_TRACE", str(trace))
    assert GUARD.main(["--fetch"], root=clone) == 0
    assert fetches(trace) == 2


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


GATES = {
    "PR-1970.json": (
        "agent_hub.notices.moved_target",
        "MOVED_TARGET_RUNNER",
    ),
}
"""The runner version gates of the hub and the raise file each one names (ADR-1299, amendment of 2026-12-22). The
notice kind `early_stop` (#2194) has none: it is listed only to the device that reported its case, whose runner carries
the change (`agent_hub.notices.early_stop`)."""


def merge_versions(root: Path) -> dict[str, int]:
    """The version each raise file of the checkout `root` gives, in merge order as the guard derives it (`run_check`):
    the raise files develop added up to the merge base with `origin/develop`, then the tree's new ones by name."""
    base = GUARD.git(root, "merge-base", GUARD.BASE_REF, "HEAD").decode().strip()
    order = GUARD.merge_order(root, base)
    head = GUARD.raises_here(root)
    here = GUARD.blobs_here(root, sorted(head.files))
    new = GUARD.new_files(head, GUARD.base_files(root, base), order, here)
    return {added.name: GUARD.FROZEN_BASE + index for index, added in enumerate([*order, *new], 1)}


def test_each_gate_names_the_version_its_raise_file_gives_in_merge_order() -> None:
    """Review 1 of #2194 at 9318e82: a gate written as a number goes stale when another raise file merges first, which
    moves the version its raise file gives. The guard's own merge order decides; a later shift fails here instead of
    leaving an older runner a notice kind it drops. It needs develop's history, which the light check fetches before
    its tests (`scripts/light_consistency.py platform guards`, `runner_raises.py --fetch`); a checkout without it skips,
    but never in the light check, where a skip would hide that the test moved to a job without the history."""
    try:
        versions = merge_versions(REPO_ROOT)
    except GUARD.Missing as missing:
        said = f"no history of {GUARD.BASE_REF} in this checkout: {missing}"
        if os.environ.get("GITHUB_ACTIONS") == "true":
            pytest.fail(said)
        pytest.skip(said)
    for name, (module, gate) in GATES.items():
        assert getattr(importlib.import_module(module), gate) == versions[name], (name, gate, versions)
