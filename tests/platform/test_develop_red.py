"""The consistency suites as the required A38 job `platform-consistency` of .github/a38.json.

The repository-wide consistency suites (the top-level tests of tests/platform, the contracts and the monitoring assets)
check registries, contracts, documents and hygiene without a database or a VM. The only required A38 job used to be
the legacy `pytest`, which leaves tests/platform out (`pytest_ignore_collect` of tests/platform/conftest.py), so develop
had to be repaired after merges for red tests of these suites (#365, #395) and fails seven of them again.

`tests/platform/develop-red.args` deselects exactly the tests develop fails, so the job guards every other test from
now on. The list may only shrink: a change that repairs one of them removes its line, and no change adds one.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import yaml

from tests.platform.test_legacy_untouched import git, merge_base

REPO_ROOT = Path(__file__).resolve().parents[2]
ARGS = "tests/platform/develop-red.args"
# Node IDs are relative to the rootdir of tests/platform/pytest.ini, the directory tests/platform.
LINE = re.compile(r"--deselect=([\w/]+\.py)::(test_\w+)(\[[\w.-]+\])?")
JOB = "platform-consistency"
WORKFLOW = ".github/workflows/platform-consistency.yml"


def lines(text: str) -> list[str]:
    return text.splitlines()


def problems(root: Path, text: str) -> list[str]:
    """Lines of the list that do not deselect exactly one existing test, and lines out of order or repeated."""
    found = []
    for line in lines(text):
        match = LINE.fullmatch(line)
        if match is None:
            found.append(f"not a deselection: {line!r}")
            continue
        path = root / "tests" / "platform" / match[1]
        if not path.is_file() or f"\ndef {match[2]}(" not in path.read_text("utf-8"):
            found.append(f"no such test: {line}")
    if lines(text) != sorted(set(lines(text))):
        found.append("not sorted or repeated")
    return found


def test_every_line_deselects_one_test_that_exists() -> None:
    assert problems(REPO_ROOT, (REPO_ROOT / ARGS).read_text("utf-8")) == []


def test_problems_are_found(tmp_path: Path) -> None:
    (tmp_path / "tests" / "platform").mkdir(parents=True)
    (tmp_path / "tests" / "platform" / "test_a.py").write_text("x = 1\n\ndef test_b(\n", "utf-8")
    good = "--deselect=test_a.py::test_b[x-1]"
    assert problems(tmp_path, good + "\n") == []
    assert problems(tmp_path, good + "\n--deselect=test_a.py::test_c\n") == [
        "no such test: --deselect=test_a.py::test_c"
    ]
    assert problems(tmp_path, "--deselect=test_z.py::test_b\n") == ["no such test: --deselect=test_z.py::test_b"]
    assert problems(tmp_path, "--deselect=tests/platform/test_a.py::test_b\n") == [
        "no such test: --deselect=tests/platform/test_a.py::test_b"
    ]
    assert problems(tmp_path, "-k b\n") == ["not a deselection: '-k b'"]
    assert problems(tmp_path, f"{good}\n{good}\n") == ["not sorted or repeated"]
    assert problems(tmp_path, f"--deselect=test_a.py::test_c\n{good}\n") == [
        "no such test: --deselect=test_a.py::test_c",
        "not sorted or repeated",
    ]


def test_the_list_only_shrinks() -> None:
    """Against the base this checkout is compared with (`origin/develop`, or the base of a local A38 run)."""
    base = merge_base()
    if not git("ls-tree", "--name-only", base, "--", ARGS).strip():
        return  # the change that brings the list
    before = set(lines(git("show", f"{base}:{ARGS}")))
    assert set(lines((REPO_ROOT / ARGS).read_text("utf-8"))) <= before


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
    assert "$(CONSISTENCY_TESTS) \\\n\t\t@tests/platform/develop-red.args\n" in makefile
