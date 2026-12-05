"""U-RUN-github HOT-43: what the commit limits count.

On 2026-12-01 the merge commit of develop into #320 was refused with `size_exceeded` ("more than 500 files"), although
develop brought 354 files of which 13 overlapped with the branch. Two causes, both fixed here and both red on the old
state:

- the workspace held test artefacts the work VM brought back (`__pycache__`, `*.pyc`, ...): the runner exports the
  workspace without `git` and added them as new files (commit `985081a9` of the same task carried 29 of them);
- a file both sides changed and the runner merged cleanly gets a blob neither side has, so it counted as new content of
  the merge commit, although it is the base's change brought in.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_runner.github import artefacts, commit, gitobj, merge_commit, merge_prep
from agent_runner.github.snapshot import SnapFile, Snapshot
from agent_runner.operations.extensions import CheckFailed

F = gitobj.FILE_MODE


def sha(data: bytes) -> str:
    return gitobj.blob_sha(data)


def snap(scratch: Path, files: dict[str, bytes]) -> Snapshot:
    (scratch / "blobs").mkdir(parents=True, exist_ok=True)
    found = {}
    for path, data in files.items():
        (scratch / "blobs" / sha(data)).write_bytes(data)
        found[path] = SnapFile(len(data), sha(data))
    return Snapshot(found, [])


def prep(**fields: object) -> merge_prep.Prep:
    values: dict[str, object] = {
        "id": "01930000-0000-7000-8000-000000000001",
        "session_id": "01930000-0000-7000-8000-000000000002",
        "repo": "octo-org/hello",
        "number": 1,
        "branch": "feature",
        "head_sha": "a" * 40,
        "base_sha": "b" * 40,
        "merge_base_sha": "c" * 40,
        "changed": {},
        "conflicts": {},
        "sides": {},
        "markers": {},
        "state": "pending",
        "commit_sha": None,
    }
    values.update(fields)
    return merge_prep.Prep(**values)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("path", "found"),
    [
        ("src/a/__pycache__/m.cpython-312.pyc", True),
        ("tests/platform/.pytest_cache/v/cache/lastfailed", True),
        ("web/node_modules/x/index.js", True),
        (".mypy_cache/3.12/x.json", True),
        ("a/.ruff_cache/x", True),
        (".venv/bin/python", True),
        ("x.pyo", True),
        (".coverage", True),
        (".coverage.host.123", True),
        ("docs/.DS_Store", True),
        ("src/agent_runner/github/commit.py", False),
        ("web/build/index.html", False),
        ("docs/pycache.md", False),
        ("coverage.md", False),
    ],
)
def test_artefacts(path: str, found: bool) -> None:
    assert artefacts.artefact(path) is found


def test_untracked_artefacts_are_never_added(tmp_path: Path) -> None:
    base = {"a.py": (F, sha(b"a")), "vendor/node_modules/kept.js": (F, sha(b"k"))}
    junk = {f"src/p{n}/__pycache__/m.cpython-312.pyc": b"pyc%d" % n for n in range(600)}
    files = {"a.py": b"a2", "vendor/node_modules/kept.js": b"k2", **junk, "tests/.pytest_cache/v": b"x"}
    found = commit.plan(base, snap(tmp_path, files), None)
    # 600 compiled files were "more than 500 files" before; now only the two tracked files change
    assert found.files_changed == 2
    assert {entry["path"] for entry in found.entries} == {"a.py", "vendor/node_modules/kept.js"}


def test_a_tracked_artefact_stays_a_normal_file(tmp_path: Path) -> None:
    base = {"a.py": (F, sha(b"a")), "lib/__pycache__/x.pyc": (F, sha(b"x"))}
    found = commit.plan(base, snap(tmp_path, {"a.py": b"a"}), None)
    assert [(entry["path"], entry["sha"]) for entry in found.entries] == [("lib/__pycache__/x.pyc", None)]


def test_the_workspace_digest_ignores_artefacts() -> None:
    clean = [("a.py", sha(b"a"))]
    assert merge_prep.digest([*clean, ("a/__pycache__/a.pyc", sha(b"p"))]) == merge_prep.digest(clean)
    assert merge_prep.digest([*clean, ("b.py", sha(b"b"))]) != merge_prep.digest(clean)


def test_clean_merges_of_the_base_do_not_count(tmp_path: Path) -> None:
    """600 files both sides changed, merged cleanly by `github.merge_base`, plus one change of the session on top."""
    head: dict[str, tuple[str, str]] = {}
    theirs: dict[str, tuple[str, str]] = {}
    changed: dict[str, list[str] | None] = {}
    files: dict[str, bytes] = {}
    for n in range(600):
        path = f"pkg/m{n}.py"
        head[path], theirs[path] = (F, sha(b"head%d" % n)), (F, sha(b"base%d" % n))
        merged = b"merged%d" % n  # a blob neither side has
        changed[path] = [F, sha(merged)]
        files[path] = merged
    head["own.py"] = theirs["own.py"] = (F, sha(b"own"))
    files["own.py"] = b"own changed by the session"
    plan = merge_commit.plan(head, theirs, snap(tmp_path, files), prep(changed=changed), {})
    assert plan.counted == frozenset({"own.py"})
    assert len(plan.upload) == 601  # still uploaded and scanned: GitHub has none of these blobs
    assert plan.plan.files_changed == 601


def test_a_resolved_conflict_counts(tmp_path: Path) -> None:
    head = {"c.py": (F, sha(b"head"))}
    theirs = {"c.py": (F, sha(b"base"))}
    found = prep(changed={"c.py": [F, sha(b"<<<<<<< x\n")]}, conflicts={"c.py": "content"}, markers={"c.py": []})
    plan = merge_commit.plan(head, theirs, snap(tmp_path, {"c.py": b"resolved\n"}), found, {})
    assert plan.counted == plan.upload == frozenset({"c.py"})


def test_own_changes_beyond_the_limit_are_still_refused(tmp_path: Path) -> None:
    head = {f"f{n}": (F, sha(b"%d" % n)) for n in range(501)}
    files = {f"f{n}": b"new%d" % n for n in range(501)}
    with pytest.raises(CheckFailed) as failed:
        merge_commit.plan(head, dict(head), snap(tmp_path, files), prep(), {})
    assert failed.value.code == "size_exceeded"
