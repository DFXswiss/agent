"""The consistency suites as the required A38 job `platform-consistency` of .github/a38.json.

The repository-wide consistency suites (the top-level tests of tests/platform, the contracts and the monitoring assets)
check registries, contracts, documents and hygiene without a database or a VM. The required A38 jobs used to be the
legacy `pytest`, which leaves tests/platform out (`pytest_ignore_collect` of tests/platform/conftest.py), and
`platform-static` (lint and types only), so develop had to be repaired after merges for red tests of these suites
(#365, #395) and fails seven of them again.

`tests/platform/develop-red.txt` lists exactly the tests develop fails; tests/platform/conftest.py marks them as strict
expected failures, so the job guards every other test from now on, and a change that repairs one of them fails until
it removes its line. The list may only shrink: no change adds a line.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import yaml

from tests.platform.conftest import DEVELOP_RED, develop_red
from tests.platform.test_legacy_untouched import git, merge_base

REPO_ROOT = Path(__file__).resolve().parents[2]
RED = "tests/platform/develop-red.txt"
# Node IDs are relative to the rootdir of tests/platform/pytest.ini, the directory tests/platform.
LINE = re.compile(r"([\w/]+\.py)::(test_\w+)(\[[\w.-]+\])?")
JOB = "platform-consistency"
WORKFLOW = ".github/workflows/platform-consistency.yml"


def problems(root: Path, text: str) -> list[str]:
    """Lines of the list that do not name exactly one existing test, and lines out of order or repeated."""
    found = []
    for line in text.splitlines():
        match = LINE.fullmatch(line)
        if match is None:
            found.append(f"not a node ID: {line!r}")
            continue
        path = root / "tests" / "platform" / match[1]
        if not path.is_file() or f"\ndef {match[2]}(" not in path.read_text("utf-8"):
            found.append(f"no such test: {line}")
    if text.splitlines() != sorted(set(text.splitlines())):
        found.append("not sorted or repeated")
    return found


def grown(root: Path, base: str) -> set[str]:
    """The lines of the list of `root` that the list at commit `base` does not have (none when `base` has no list)."""
    if not git("ls-tree", "--name-only", base, "--", RED, root=root).strip():
        return set()
    before = set(git("show", f"{base}:{RED}", root=root).splitlines())
    return set((root / RED).read_text("utf-8").splitlines()) - before


def test_the_list_is_the_one_the_suites_read() -> None:
    assert DEVELOP_RED == REPO_ROOT / RED
    assert develop_red() == frozenset((REPO_ROOT / RED).read_text("utf-8").splitlines())


def test_every_line_names_one_test_that_exists() -> None:
    assert problems(REPO_ROOT, (REPO_ROOT / RED).read_text("utf-8")) == []


def test_problems_are_found(tmp_path: Path) -> None:
    (tmp_path / "tests" / "platform").mkdir(parents=True)
    (tmp_path / "tests" / "platform" / "test_a.py").write_text("x = 1\n\ndef test_b(\n", "utf-8")
    good = "test_a.py::test_b[x-1]"
    assert problems(tmp_path, good + "\n") == []
    assert problems(tmp_path, good + "\ntest_a.py::test_c\n") == ["no such test: test_a.py::test_c"]
    assert problems(tmp_path, "test_z.py::test_b\n") == ["no such test: test_z.py::test_b"]
    assert problems(tmp_path, "tests/platform/test_a.py::test_b\n") == [
        "no such test: tests/platform/test_a.py::test_b"
    ]
    assert problems(tmp_path, "--deselect=test_a.py::test_b\n") == ["not a node ID: '--deselect=test_a.py::test_b'"]
    assert problems(tmp_path, f"{good}\n{good}\n") == ["not sorted or repeated"]
    assert problems(tmp_path, f"test_a.py::test_c\n{good}\n") == [
        "no such test: test_a.py::test_c",
        "not sorted or repeated",
    ]


def test_the_list_only_shrinks() -> None:
    """Against the base this checkout is compared with (`origin/develop`, or the base of a local A38 run)."""
    assert grown(REPO_ROOT, merge_base()) == set()


def test_grown(tmp_path: Path) -> None:
    def commit(message: str) -> str:
        git("add", "-A", root=tmp_path)
        git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", message, root=tmp_path)
        return git("rev-parse", "HEAD", root=tmp_path).strip()

    git("init", "-q", root=tmp_path)
    (tmp_path / "README.md").write_text("x\n", "utf-8")
    without = commit("Without the list.")
    red = tmp_path / RED
    red.parent.mkdir(parents=True)
    red.write_text("a.py::test_a\nb.py::test_b\n", "utf-8")
    assert grown(tmp_path, without) == set()  # the change that brings the list
    listed = commit("The list.")
    red.write_text("a.py::test_a\n", "utf-8")
    assert grown(tmp_path, listed) == set()  # a repaired test leaves
    red.write_text("a.py::test_a\nb.py::test_b\nc.py::test_c\n", "utf-8")
    assert grown(tmp_path, listed) == {"c.py::test_c"}  # a new red test may not join


def test_the_a38_job_and_its_workflow_run_the_same_commands() -> None:
    policy = json.loads((REPO_ROOT / ".github" / "a38.json").read_text("utf-8"))
    [job] = [job for job in policy["jobs"] if job["id"] == JOB]
    assert (job["workflow"], job["job"]) == (WORKFLOW, "consistency")
    steps = job["executor"]["config"]["steps"]
    assert [" ".join(step) for step in steps] == [
        "python3 -m pip install -q -e .[platform,platform-test,hub]",
        "npm ci --prefix contracts --no-audit --no-fund",
        "make PYTHON=python3 platform-consistency",
    ]
    workflow = yaml.safe_load((REPO_ROOT / WORKFLOW).read_text("utf-8"))
    runs = [shlex.split(step["run"]) for step in workflow["jobs"]["consistency"]["steps"] if "run" in step]
    assert runs == steps
    makefile = (REPO_ROOT / "Makefile").read_text("utf-8")
    assert "\nCONSISTENCY_TESTS = $(TOP_TESTS) tests/platform/contracts tests/platform/monitoring\n" in makefile
