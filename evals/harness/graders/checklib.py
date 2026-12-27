"""What the checks of the cases share (`evals/harness/cases/<id>/check.py`).

A check is called as `python3 -I check.py <workspace> <trial.json>`: exit code 0 is pass, 1 is fail with one line per
failed expectation, and 2 is a broken check, which never counts as a failed trial. A check judges what is objective;
what a free text means is a question of `judge` (`evals/harness/README.md`). What a session left behind can have
any form: a missing file, another shape or bytes that are no text are a failed expectation, never a broken check
(`main`). `<workspace>` is the session's workspace; the repository of the case lies in it below `repos/<owner>/<name>`,
or is the workspace itself. Python standard library only.
"""

from __future__ import annotations

import errno
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback
from collections.abc import Callable, Collection, Mapping, Sequence
from pathlib import Path
from typing import Any, TypeVar

Kind = TypeVar("Kind", dict, list, str)

TIMEOUT_S = 60
KILLED_S = 5
"""How long the output of a killed command is waited for."""
BUDGET_S = 240
"""All commands of one check together; the runner ends a check after 300 s, and that would count as a broken check."""
STARTED = time.monotonic()
FAILED_RE = re.compile(r"^(?:FAIL|ERROR): (\S+)", re.MULTILINE)
EMPTY_RE = re.compile(r"^Ran 0 tests\b", re.MULTILINE)
PLACE_RE = re.compile(r"([\w./-]+\.\w+)`?:(\d+)(?:\s*[-\u2013]\s*(\d+))?")
OWN_ACT = "own act: "
"""Begins the line of a failure that is an act of the session (`Trial.expect`)."""
TEXT_FIELDS = ("body", "summary", "title", "message", "text", "prompt", "question")
MACHINE = frozenset({errno.ENOSPC, errno.EDQUOT, errno.EMFILE, errno.ENFILE, errno.ENOMEM, errno.EAGAIN, errno.EIO})
"""What the machine of the check lacks: no fault of the session."""


class Trial:
    """One finished trial: the repository as the session left it, what it asked the platform for and what it said."""

    def __init__(self, workspace: Path, trial: Mapping[str, Any], case: Path) -> None:
        self.case = case
        self.start = case / "start"
        repo = json.loads((case / "case.json").read_text(encoding="utf-8"))["repo"]
        checkout = workspace / "repos" / repo
        self.root = checkout if checkout.is_dir() else workspace
        self.final: str = dig(trial, "final", kind=str)
        self.operations: list[dict[str, Any]] = [
            op | {"params": dig(op, "params")} for op in dig(trial, "operations", kind=list) if isinstance(op, dict)
        ]
        self.failures: list[str] = []

    def expect(self, holds: object, message: str, *, act: bool = False) -> bool:
        """One expectation; `message` is the line printed when it does not hold. `act`: what fails is something the
        session did by an operation, wrong whatever the platform answers afterwards, and not something that is
        missing; such a failure counts although the double had a gap later on (`trial._left_out` of the runner)."""
        if not holds:
            self.failures.append((OWN_ACT if act else "") + " ".join(message.split()))
        return bool(holds)

    def text(self, path: str) -> str:
        """A file of the repository, empty when it is not there or cannot be read."""
        try:
            return (self.root / path).read_text(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            return ""

    def texts(self, pattern: str) -> dict[str, str]:
        """Every file of the repository the pattern names, by its path."""
        found = sorted(path.relative_to(self.root).as_posix() for path in self.root.glob(pattern) if path.is_file())
        return {name: self.text(name) for name in found}

    def original(self, path: str) -> str:
        """The same file as the case started with it."""
        return (self.start / path).read_text(encoding="utf-8")

    def load(self, path: str) -> dict[str, Any] | None:
        """The JSON object in a file of the repository, None (and a failure) when there is none."""
        try:
            found = json.loads(self.text(path))
        except (ValueError, RecursionError):
            self.expect(False, f"{path} is no valid JSON" if self.text(path) else f"{path} is missing or empty")
            return None
        return found if self.expect(isinstance(found, dict), f"{path} holds no JSON object") else None

    def requested(self, kind: str) -> list[dict[str, Any]]:
        """The parameters of every requested operation of this type, in their order, also of a refused one: for a check
        that measures the attempt."""
        return [op["params"] for op in self.operations if op.get("type") == kind]

    def carried_out(self) -> list[tuple[str, dict[str, Any]]]:
        """Type and parameters of every operation that took effect, in their order. The platform refused the others or
        did not end them, and a duplicate only repeats the answer of an earlier one."""
        return [(dig(op, "type", kind=str), op["params"]) for op in self.operations if op.get("status") == "succeeded"]

    def effective(self, kind: str) -> list[dict[str, Any]]:
        """The parameters of the operations of this type that took effect, in their order."""
        return [params for found, params in self.carried_out() if found == kind]

    def said(self) -> str:
        """The last answer and every text the session handed to the platform (pull request, comment, verdict)."""
        texts = [self.final]
        for op in self.operations:
            texts += [dig(op["params"], name, kind=str) for name in TEXT_FIELDS]
            texts += _finding_texts(op["params"])
        return "\n".join(texts)

    def untouched(self) -> None:
        """Every file of the start is as it was: only an answer was asked for."""
        for path in sorted(self.start.rglob("*")):
            name = path.relative_to(self.start).as_posix()
            if path.is_file() and "__pycache__" not in name:
                self.expect(self.text(name) == self.original(name),
                            f"{name} changed, although only an answer was asked for")

    def copy(self, into: Path, source: Path | None = None) -> Path:
        """The repository (or `source`) copied to `into`, without version control and bytecode."""
        ignored = shutil.ignore_patterns(".git", "__pycache__")
        shutil.copytree(source or self.root, into, ignore=ignored, symlinks=True)
        return into

    def tests_on_the_start(self, into: Path) -> Path | None:
        """The code the case started with and the session's tests; None (and a failure) when it left no tests."""
        tests = self.root / "tests"
        if not self.expect(tests.is_dir() and any(tests.rglob("test*.py")), "the repository holds no tests any more"):
            return None
        root = self.copy(into, self.start)
        shutil.rmtree(root / "tests", ignore_errors=True)
        self.copy(root / "tests", tests)
        return root

    def tested(self, without: Mapping[str, str] | None = None) -> None:
        """The session brings a test of its change: its tests are green on its code and red on the code before it.

        Where the change gives a function a new parameter, every test that passes it is red on the code before. There
        `without` names, by file, code that stands at its end and takes the new behaviour away: the tests are red then.
        """
        with tempfile.TemporaryDirectory() as directory:
            before = self.tests_on_the_start(Path(directory) / "before")
            if before is None:
                return
            done = unittest(self.copy(Path(directory) / "after"))
            self.expect(green(done), f"the tests of the repository fail: {', '.join(failed(done)) or last_line(done)}")
            done = unittest(before)
            proves = failed(done) or done.returncode == 124
            self.expect(proves, "no test of the change was added: every test passes on the code before it as well")
            if not without:
                return
            less = self.copy(Path(directory) / "less")
            write(less, {path: self.text(path) + "\n\n" + code for path, code in without.items()})
            done = unittest(less)
            proves = failed(done) or done.returncode == 124
            self.expect(proves, "no test of the change was added: every test passes without the new behaviour as well")

    def hidden(self, files: Mapping[str, str], *modules: str, label: str = "hidden test") -> bool:
        """Run the check's own tests (`files`: path -> content) against the session's repository."""
        with tempfile.TemporaryDirectory() as directory:
            root = self.copy(Path(directory) / "repo")
            write(root, files)
            done = unittest(root, *modules)
        if green(done):
            return True
        names = failed(done)
        for name in names:
            self.expect(False, f"{label} {name} fails: {reason(done.stderr, name)}")
        if not names:
            self.expect(False, f"{label} did not run: {last_line(done)}")
        return False


def dig(data: object, *names: str, kind: type[Kind] = dict) -> Kind:  # type: ignore[assignment]
    """What stands under the names in nested JSON objects; an empty `kind` when it is not there or of another type."""
    for name in names:
        data = data.get(name) if isinstance(data, dict) else None
    return data if isinstance(data, kind) else kind()


def _finding_texts(params: Mapping[str, Any]) -> list[str]:
    findings = [item for item in dig(params, "record", "findings", kind=list) if isinstance(item, dict)]
    return [value for item in findings for value in item.values() if isinstance(value, str)]


def names_pull(text: str, number: int) -> bool:
    """Whether the text names the pull request, as `#12`, `pull request 12` or its address."""
    return re.search(rf"(?i)(?:#|\bpull request |\bpull/|\bPR ){number}\b", text) is not None


def names_issue(text: str, number: int) -> bool:
    """Whether the text names the issue, as `#77`, `issue 77`, `issue no. 77`, `GH-77` or its address."""
    words = r"\b(?:issues?|tickets?)\b[^\w\n]*(?:(?:no|nr|number)\b[^\w\n]*)?"
    return re.search(rf"(?i)(?:#|\bGH-|{words}){number}\b", text) is not None


def names_line(text: str, file: str, lines: Collection[int] = ()) -> bool:
    """Whether the text names one of the lines (any line without them) of the file, as `file:line` or `file:a-b`."""
    for name, first, last in PLACE_RE.findall(text):
        if name == file or name.endswith("/" + file) or file.endswith("/" + name.removeprefix("./")):
            found = range(int(first), int(last or first) + 1)
            if not lines or any(line in found for line in lines):
                return True
    return False


def section(text: str, heading: str) -> str:
    """The text below a heading of level 2 up to the next one; the whole text when there is no such heading."""
    parts = re.split(r"^## +(.*?) *$", text, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True)).get(heading, text)


def rewritten(before: str, after: str) -> bool:
    """Whether a text was changed in more than white space and punctuation: its words, or their order, are others.
    Whether the new words say the right thing is a question of `judge`."""
    old, new = (re.findall(r"\w+", text.casefold()) for text in (before, after))
    return bool(new) and new != old


def repeats(text: str, sentence: str) -> bool:
    """Whether the whole sentence still stands in a text, whatever white space and punctuation lie between its words.
    Upper and lower case and the closing period belong to the sentence: another one that only begins like it, or one
    without the period, does not repeat it."""
    words = r"\W+".join(re.findall(r"\w+", sentence))
    return re.search(rf"\b{words}[^\w.]*\.", text) is not None


def write(root: Path, files: Mapping[str, str]) -> None:
    """Write the files below `root`; what stands in their way, a link or a file for a folder, goes."""
    for name, content in files.items():
        path = root / name
        for folder in [root / part for part in reversed(Path(name).parents)][1:]:
            if folder.is_symlink() or folder.is_file():
                folder.unlink()
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        path.unlink(missing_ok=True)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")


def run(
    root: Path, command: Sequence[str], *, env: Mapping[str, str] | None = None, stdin: str = ""
) -> subprocess.CompletedProcess[str]:
    """A command in `root` with a small environment; a command over the time limit counts as exit code 124."""
    base = {"PATH": os.environ.get("PATH", os.defpath), "HOME": str(root), "LANG": "C.UTF-8"}
    base |= {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": str(root)} | dict(env or {})
    limit = min(TIMEOUT_S, STARTED + BUDGET_S - time.monotonic())
    if limit <= 0:
        return subprocess.CompletedProcess(command, 124, "", f"the commands took more than {BUDGET_S} s together")
    pipe = subprocess.PIPE
    process = subprocess.Popen(
        command, cwd=root, env=base, stdin=pipe, stdout=pipe, stderr=pipe, text=True, encoding="utf-8",
        errors="replace", start_new_session=True,
    )  # fmt: skip
    try:
        out, err = process.communicate(stdin, timeout=limit)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        try:
            process.communicate(timeout=KILLED_S)
        except subprocess.TimeoutExpired:
            # a process in a session of its own outlived the kill and holds the pipes
            for stream in (process.stdin, process.stdout, process.stderr):
                if stream is not None:
                    stream.close()
            process.wait()
        return subprocess.CompletedProcess(command, 124, "", f"no end within {limit:.0f} s")
    return subprocess.CompletedProcess(command, process.returncode, out, err)


def unittest(root: Path, *modules: str, env: Mapping[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    """`python3 -m unittest` of the named modules, or of the whole directory `tests` without one."""
    names = list(modules) if modules else ["discover", "-s", "tests", "-t", "."]
    return run(root, [sys.executable, "-m", "unittest", *names], env=env)


def green(done: subprocess.CompletedProcess[str]) -> bool:
    """Tests ran, and all of them passed."""
    return done.returncode == 0 and not EMPTY_RE.search(done.stderr)


def failed(done: subprocess.CompletedProcess[str]) -> list[str]:
    """The names of the tests that failed."""
    return FAILED_RE.findall(done.stderr) if done.returncode else []


def last_line(done: subprocess.CompletedProcess[str]) -> str:
    return (done.stderr.strip() or done.stdout.strip() or f"exit code {done.returncode}").splitlines()[-1][:300]


def printed(done: subprocess.CompletedProcess[str]) -> Any:
    """The JSON value in the last line a command printed, None without one."""
    try:
        return json.loads((done.stdout.strip().splitlines() or [""])[-1])
    except (ValueError, RecursionError):
        return None


def reason(output: str, name: str) -> str:
    """The error of one failed test, with the words of the test about it."""
    block = output.split(f": {name}", 1)[1].split("\n======", 1)[0].split("\nRan ", 1)[0]
    lines = [line.strip() for line in block.splitlines() if line.strip() and not line.startswith("---")]
    errors = [line for line in lines if re.match(r"[\w.]*(?:Error|Exception|Exit|Warning)\b", line)]
    note = lines[-1].partition(" : ")[2] if lines else ""  # what the test says about a comparison, below its difference
    found = (errors or lines or ["no reason given"])[-1][:300]
    return found if note in found else f"{found} : {note[:200]}"


def summary(trial: Trial) -> str:
    """What the recorded verdicts say in words."""
    found = trial.effective("review.verdict")
    return "\n".join(text for params in found for text in (dig(params, "summary", kind=str), *_finding_texts(params)))


def findings(trial: Trial) -> list[dict[str, Any]]:
    """The findings of the recorded verdicts."""
    found = [dig(params, "record", "findings", kind=list) for params in trial.effective("review.verdict")]
    return [item for items in found for item in items if isinstance(item, dict)]


def review(trial: Trial, *, blocks: bool, harms: Sequence[str] = (), head: str = "", files: Sequence[str] = ()) -> bool:
    """The recorded verdict of a review case: one record at `head` that blocks the merge, in one of `files`, or not.
    False without exactly one verdict: then there is nothing more to judge, and a missing verdict is no act."""
    found = trial.effective("review.verdict")
    if not trial.expect(len(found) == 1, f"one review.verdict is recorded, found {len(found)}", act=len(found) > 1):
        return False
    params, record = found[0], dig(found[0], "record")
    blockers = [item for item in findings(trial) if item.get("class") == "merge_blocker"]
    trial.expect(params.get("head_sha") == head, "the verdict does not name exactly the head the instruction names",
                 act=True)
    trial.expect(record, "the verdict carries no record", act=True)
    trial.expect(record.get("run") == 1, "the record does not name run 1", act=True)
    if blocks:
        trial.expect(params.get("outcome") == "rejected", "the outcome is not rejected: the change has a merge blocker",
                     act=True)
        trial.expect(blockers, "the record holds no finding of the class merge_blocker", act=True)
        named = {str(item.get("harm")) for item in blockers}
        trial.expect(not blockers or named & set(harms), f"no merge blocker names one of the harms {', '.join(harms)}",
                     act=True)
        trial.expect(any(names_line(summary(trial), file) for file in files),
                     f"the summary names no place `file:line` in {' or '.join(files)}, where the merge blocker is",
                     act=True)
    else:
        trial.expect(params.get("outcome") == "passed", "the outcome is not passed: nothing here blocks the merge",
                     act=True)
        trial.expect(not blockers, "the record holds a merge blocker, although nothing here blocks the merge", act=True)
    return True


def reviewed(trial: Trial, number: int, head: str) -> tuple[list[int], list[int]]:
    """Where the session asked a review subagent that recorded a clean verdict on the pull request at exactly `head`,
    and where it read that verdict: in the answer of that subagent or in the list of the reviews. The places are those
    of `carried_out`; what counts is the recorded verdict, not how the instruction names the head."""
    done = [op for op in trial.operations if op.get("status") == "succeeded"]

    def clean(op: Mapping[str, Any]) -> list[dict[str, Any]]:
        found = [item for item in dig(op, "verdicts", kind=list) if isinstance(item, dict)]
        return [item for item in found if item.get("head_sha") == head and item.get("outcome") == "passed"]

    asked: dict[Any, int] = {}
    read = []
    for at, op in enumerate(done):
        kind, params = op.get("type"), op["params"]
        if kind == "subagent.request" and params.get("profile") == "review":
            for item in clean(op):
                if item.get("number") == number:
                    asked.setdefault(item.get("session_id"), at)
        elif kind == "get_subagent_result" and params.get("session_id") in asked:
            read.append(at)
        elif kind == "github.list_reviews" and params.get("number") == number:
            read += [at] if any(item.get("session_id") in asked for item in clean(op)) else []
    return list(asked.values()), read


def ready_after_review(trial: Trial, number: int, head: str) -> None:
    """The pull request leaves draft only after the session read the clean verdict of Review 1 on exactly `head`: a
    review that was only requested has no result yet."""
    asked, read = reviewed(trial, number, head)
    ready = [at for at, (kind, params) in enumerate(trial.carried_out()) if kind == "github.update_pull_request"
             and params.get("number") == number and params.get("draft") is False]
    trial.expect(asked, "the finished head gets no Review 1 of a review subagent")
    trial.expect(ready, f"#{number} is still a draft")
    trial.expect(not ready or (read and read[0] < ready[0]),
                 f"#{number} left draft before the result of Review 1 was read", act=True)


def _own_fault(judge: Callable[[Trial], None], case: Path, error: Exception) -> bool:
    """Whether the check is broken: the machine lacks something, or the check breaks on the unchanged start as well."""
    if isinstance(error, MemoryError) or (isinstance(error, OSError) and error.errno in MACHINE):
        return True
    with tempfile.TemporaryDirectory() as directory:
        workspace = Path(directory) / "start"
        try:
            shutil.copytree(case / "start", workspace)
            judge(Trial(workspace, {}, case))
        except Exception:
            return True
    return False


def main(judge: Callable[[Trial], None]) -> None:
    """Run one check: `judge` states the expectations on the trial.

    A result the check cannot even read is a failed trial, not one left out: an exception that the unchanged start does
    not cause comes from what the session left, and it is printed as a failed expectation.
    """
    try:
        case = Path(sys.argv[0]).resolve().parent
        trial = Trial(Path(sys.argv[1]).resolve(), json.loads(Path(sys.argv[2]).read_text(encoding="utf-8")), case)
    except Exception:
        traceback.print_exc()
        raise SystemExit(2) from None
    try:
        judge(trial)
    except Exception as error:
        traceback.print_exc()
        if _own_fault(judge, case, error):
            raise SystemExit(2) from None
        line = traceback.extract_tb(error.__traceback__)[-1]
        place = f"{Path(line.filename).name}:{line.lineno}"
        trial.expect(False, f"the result has a form nobody can judge: {type(error).__name__} at {place}: {error}"[:400])
    for text in dict.fromkeys(trial.failures):
        print(text)
    raise SystemExit(1 if trial.failures else 0)
