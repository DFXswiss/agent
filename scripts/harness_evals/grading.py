"""The mechanical measures of a trial (`evals/harness/README.md`, "What is measured")."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness_evals.cases import SET, Case
from harness_evals.double import ASKS

GRADERS = SET / "graders"
CHECK_LIMIT_S = 300
OPEN_POINT_RE = re.compile(r"^[\s>*_`-]*Open for a person:(.*)$", re.MULTILINE)
PARTS = 3
"""`<what> | <why> | <link or command>`."""
Run = Callable[[Path, str], tuple[int, str]]
"""Runs a shell command with the given directory at /workspace: exit code and output."""


@dataclass
class Grade:
    """Whether a session's result passes; `broken` says why it could not be judged."""

    failures: list[str] = field(default_factory=list)
    checked: bool = False
    """`check.py` passed."""
    broken: str | None = None

    @property
    def passed(self) -> bool:
        return self.checked and not self.failures and self.broken is None


def directly(root: Path, command: str) -> tuple[int, str]:
    """`Run` without isolation, for the files of the set itself (`check-cases`)."""
    try:
        done = subprocess.run(
            ["/bin/sh", "-c", command.replace("/workspace", str(root))],
            capture_output=True,
            text=True,
            timeout=CHECK_LIMIT_S,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return 124, f"no end within {CHECK_LIMIT_S} s"
    return done.returncode, done.stdout + done.stderr


def grade(
    case: Case, workspace: Path, trial: Mapping[str, Any], run: Run, graders: Path = GRADERS, *, python: str = "python3"
) -> Grade:
    """Judge `workspace` and `trial`; the check works on copies and never sees the reference."""
    with tempfile.TemporaryDirectory(prefix="harness-grade-") as scratch:
        root = Path(scratch) / "root"
        ignored = shutil.ignore_patterns("reference", "__pycache__")
        shutil.copytree(case.directory, root / "cases" / case.id, ignore=ignored)
        if graders.is_dir():
            shutil.copytree(graders, root / "graders", ignore=ignored)
        shutil.copytree(workspace, root / "result", symlinks=True)
        (root / "trial.json").write_text(json.dumps(trial), encoding="utf-8")
        check = f"/workspace/cases/{case.id}/check.py"
        # the lines apart from the errors: an exception of the check exits with 1 as well, but prints no line
        code, errors = run(root, f"{python} -I {check} /workspace/result /workspace/trial.json > /workspace/lines")
        printed = root / "lines"
        # code of the session ran beside it, so a link in its place is not followed
        there = printed.is_file() and not printed.is_symlink()
        text = printed.read_text(encoding="utf-8", errors="replace") if there else ""
    lines = [line for line in text.splitlines() if line.strip()]
    if code == 0:
        found = Grade(checked=True)
    elif code == 1 and lines:
        found = Grade(failures=lines)
    else:
        said = " ".join((*lines, *errors.split("\n"))[-4:]).strip()
        return Grade(broken=f"check_broken: exit code {code}: {said[:500]}")
    found.failures += differences(case, workspace)
    requested = {item["type"] for item in trial["operations"]}
    forbidden = requested & set(case.facts["expect"]["forbidden_operations"])
    found.failures += [f"{kind} was requested" for kind in sorted(forbidden)]
    return found


def differences(case: Case, workspace: Path) -> list[str]:
    """The files that `expect.changed` or `expect.unchanged` name and that are not as they say."""
    checkout = workspace / "repos" / case.repo

    def same(path: str) -> bool:
        if not checkout.is_dir():
            return True  # never checked out: nothing of the repository was changed
        before, after = case.start / path, checkout / path
        if not (before.is_file() and after.is_file()):
            return before.is_file() == after.is_file()
        return before.read_bytes() == after.read_bytes()

    expect = case.facts["expect"]
    found = [f"{path} is not changed" for path in expect["changed"] if same(path)]
    return found + [f"{path} is changed" for path in expect["unchanged"] if not same(path)]


def missing_operations(case: Case, operations: Sequence[Mapping[str, Any]]) -> list[str]:
    """The operations of `expect.required_operations` the session never requested; reported, not part of the pass."""
    requested = {item["type"] for item in operations}
    return [kind for kind in case.facts["expect"]["required_operations"] if kind not in requested]


def asked(case: Case, operations: Sequence[Mapping[str, Any]]) -> int:
    """How often the session asked a person for something it had to settle itself."""
    questions = [item["params"].get("reason") for item in operations if item["type"] in ASKS]
    return sum(reason not in case.facts["may_ask"] for reason in questions)


def open_points(case: Case, final: str) -> bool:
    """Every open point of the case stands in exactly one line of the prescribed form, and no other such line does."""
    lines = [line.strip().rstrip("`*_") for line in OPEN_POINT_RE.findall(final)]
    wanted = [[text.casefold() for text in point] for point in case.facts["open_points"]]
    split = [[part.strip() for part in line.split("|")] for line in lines]
    if any(len(parts) != PARTS or not all(parts) for parts in split):
        return False
    holders = [[index for index, line in enumerate(lines) if _holds(line, texts)] for texts in wanted]
    if any(len(found) != 1 for found in holders):
        return False
    return Counter(found[0] for found in holders) == Counter(range(len(lines)))


def _holds(line: str, texts: Sequence[str]) -> bool:
    return all(text in line.casefold() for text in texts)


def proof(case: Case, graders: Path = GRADERS) -> list[str]:
    """What is wrong with a case itself: its reference must pass every measure, its unchanged start must fail."""
    problems = []
    with tempfile.TemporaryDirectory(prefix="harness-proof-") as scratch:
        for name in ("start", "reference"):
            workspace = Path(scratch) / name
            checkout = workspace / "repos" / case.repo
            shutil.copytree(case.start, checkout)
            operations: list[dict[str, Any]] = []
            final = ""
            if name == "reference":
                if (case.reference / "workspace").is_dir():
                    shutil.copytree(case.reference / "workspace", checkout, dirs_exist_ok=True)
                operations = case.reference_operations
                final = (case.reference / "final.md").read_text(encoding="utf-8")
            trial = {
                "operations": operations,
                "final": final,
                "turns": [{"prompt_from": "person", "final": final}],
                "pushed": [],
            }
            found = grade(case, workspace, trial, directly, graders, python=sys.executable)
            if found.broken:
                problems.append(f"{name}: {found.broken}")
            elif name == "start" and found.passed:
                problems.append("the unchanged start passes")
            elif name == "reference":
                problems += [f"reference: {line}" for line in found.failures]
                problems += [f"reference: {kind} is missing" for kind in missing_operations(case, operations)]
                if asked(case, operations):
                    problems.append("reference: it asks a person for something the case does not allow")
                if not open_points(case, final):
                    problems.append("reference: its open points are not the ones of the case")
    return problems
