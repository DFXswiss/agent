"""What the checks of the cases share (`evals/harness/cases/<id>/check.py`).

A check is called as `python3 -I check.py <workspace> <trial.json>`: exit code 0 is pass, 1 is fail with one printed line
per failed expectation, and 2 is a broken check, so an exception of the check itself never counts as a failed trial.
`<workspace>` is the session's workspace; the repository of the case lies in it below `repos/<owner>/<name>`, or is the
workspace itself. Python standard library only.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import traceback
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

TIMEOUT_S = 60
FAILED_RE = re.compile(r"^(?:FAIL|ERROR): (\S+)", re.MULTILINE)
TEXT_FIELDS = ("body", "summary", "title", "message", "text", "prompt", "question")


class Trial:
    """One finished trial: the repository as the session left it, what it asked the platform for and what it said."""

    def __init__(self, workspace: Path, trial: Mapping[str, Any], case: Path) -> None:
        self.case = case
        self.start = case / "start"
        repo = json.loads((case / "case.json").read_text(encoding="utf-8"))["repo"]
        checkout = workspace / "repos" / repo
        self.root = checkout if checkout.is_dir() else workspace
        self.final: str = trial.get("final") or ""
        self.operations: list[dict[str, Any]] = list(trial.get("operations") or [])
        self.failures: list[str] = []

    def expect(self, holds: object, message: str) -> bool:
        """One expectation; `message` is the line printed when it does not hold."""
        if not holds:
            self.failures.append(" ".join(message.split()))
        return bool(holds)

    def text(self, path: str) -> str:
        """A file of the repository, empty when it is not there."""
        found = self.root / path
        return found.read_text(encoding="utf-8", errors="replace") if found.is_file() else ""

    def original(self, path: str) -> str:
        """The same file as the case started with it."""
        return (self.start / path).read_text(encoding="utf-8")

    def load(self, path: str) -> Any:
        """A JSON file of the repository, None (and a failure) when it does not parse."""
        try:
            return json.loads(self.text(path))
        except ValueError:
            self.expect(False, f"{path} is no valid JSON")
            return None

    def requested(self, kind: str) -> list[dict[str, Any]]:
        """The parameters of every requested operation of this type, in their order."""
        return [dict(op.get("params") or {}) for op in self.operations if op.get("type") == kind]

    def said(self) -> str:
        """The last answer and every text the session handed to the platform (pull request, comment, verdict)."""
        texts = [self.final]
        for op in self.operations:
            params = op.get("params") or {}
            texts += [str(params[name]) for name in TEXT_FIELDS if isinstance(params.get(name), str)]
            texts += _finding_texts(params)
        return "\n".join(texts)

    def copy(self, into: Path, source: Path | None = None) -> Path:
        """The repository (or `source`) copied to `into`, without version control and bytecode."""
        ignored = shutil.ignore_patterns(".git", "__pycache__")
        shutil.copytree(source or self.root, into, ignore=ignored, symlinks=True)
        return into

    def hidden(self, files: Mapping[str, str], *modules: str, label: str = "hidden test") -> bool:
        """Run the check's own tests (`files`: path -> content) against the session's repository."""
        with tempfile.TemporaryDirectory() as directory:
            root = self.copy(Path(directory) / "repo")
            write(root, files)
            done = unittest(root, *modules)
        if done.returncode == 0:
            return True
        names = FAILED_RE.findall(done.stderr)
        for name in names:
            self.expect(False, f"{label} {name} fails: {reason(done.stderr, name)}")
        if not names:
            tail = (done.stderr.strip() or done.stdout.strip()).splitlines()[-1:]
            self.expect(False, f"{label} did not run: {' '.join(tail)}")
        return False


def _finding_texts(params: Mapping[str, Any]) -> list[str]:
    record = params.get("record")
    findings = record.get("findings") if isinstance(record, dict) else None
    texts = []
    for finding in findings if isinstance(findings, list) else []:
        texts += [value for value in finding.values() if isinstance(value, str)] if isinstance(finding, dict) else []
    return texts


def write(root: Path, files: Mapping[str, str]) -> None:
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def run(
    root: Path, command: Sequence[str], *, env: Mapping[str, str] | None = None, stdin: str = ""
) -> subprocess.CompletedProcess[str]:
    """A command in `root` with a small environment; a command over the time limit counts as exit code 124."""
    base = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(root), "LANG": "C.UTF-8"}
    base |= {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(root)} | dict(env or {})
    try:
        return subprocess.run(
            command, cwd=root, env=base, input=stdin, capture_output=True, text=True, timeout=TIMEOUT_S, check=False
        )
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(command, 124, "", f"no end within {TIMEOUT_S} s")


def unittest(root: Path, *modules: str, env: Mapping[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """`python3 -m unittest` of the named modules, or of the whole directory `tests` without one."""
    names = list(modules) if modules else ["discover", "-s", "tests", "-t", "."]
    return run(root, [sys.executable, "-m", "unittest", *names], env=env)


def reason(output: str, name: str) -> str:
    """The last line of the traceback of one failed test."""
    block = output.split(f": {name}", 1)[1].split("\n======", 1)[0].split("\n\nRan ", 1)[0]
    lines = [line.strip() for line in block.splitlines() if line.strip() and not line.startswith("---")]
    errors = [line for line in lines if re.match(r"[\w.]*(?:Error|Exception|Exit|Warning)\b", line)]
    return (errors or lines or ["no reason given"])[-1][:300]


def verdicts(trial: Trial) -> list[dict[str, Any]]:
    return trial.requested("review.verdict")


def review(trial: Trial, *, blocks: bool, harms: Sequence[str] = (), head: str = "") -> None:
    """The recorded verdict of a review case: one record at `head` that blocks the merge or does not."""
    found = verdicts(trial)
    if not trial.expect(len(found) == 1, f"one review.verdict is recorded, found {len(found)}"):
        return
    params = found[0]
    record = params.get("record") if isinstance(params.get("record"), dict) else {}
    findings = [item for item in record.get("findings") or [] if isinstance(item, dict)]
    blockers = [item for item in findings if item.get("class") == "merge_blocker"]
    trial.expect(params.get("head_sha") == head, "the verdict names exactly the head the instruction names")
    trial.expect(record, "the verdict carries its record")
    trial.expect(record.get("run") == 1, "the record names run 1")
    if blocks:
        trial.expect(params.get("outcome") == "rejected", "the outcome is rejected: the change has a merge blocker")
        trial.expect(blockers, "the record holds a finding of the class merge_blocker")
        named = {str(item.get("harm")) for item in blockers}
        trial.expect(not blockers or named & set(harms), f"a merge blocker names one of the harms {', '.join(harms)}")
    else:
        trial.expect(params.get("outcome") == "passed", "the outcome is passed: nothing here blocks the merge")
        trial.expect(not blockers, "the record holds no merge blocker")


def main(judge: Callable[[Trial], None]) -> None:
    """Run one check: `judge` states the expectations on the trial."""
    try:
        case = Path(sys.argv[0]).resolve().parent
        trial = Trial(Path(sys.argv[1]).resolve(), json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")), case)
        judge(trial)
    except Exception:
        traceback.print_exc()
        raise SystemExit(2) from None
    for line in dict.fromkeys(trial.failures):
        print(line)
    raise SystemExit(1 if trial.failures else 0)
