"""The mechanical measures of a trial (`evals/harness/README.md`, "What is measured")."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from harness_evals import judge
from harness_evals.cases import SET, Case
from harness_evals.double import ASKS
from harness_evals.tree import Tree

GRADERS = SET / "graders"
CHECK_LIMIT_S = 300
MAX_LINES = 1 << 20
"""How much of the lines of a check is read."""
HANDED_RE = re.compile(r"^[\s>*_`-]*Open for a person:", re.MULTILINE | re.IGNORECASE)
"""A line that hands work to a person: no session writes one (ADR-2911)."""
WORD_RE = re.compile(r"[^\W\d_]{4,}|\d+")
"""The words that carry a meaning, and numbers."""
OWN_ACT = "own act: "
"""Begins a line of a check about something the session did, wrong whatever the platform answers later (`checklib`)."""
INSTRUCT = "subagent.instruct"
REQUEST = "subagent.request"
Run = Callable[[Path, str], tuple[int, str]]
"""Runs a shell command with the given directory at /workspace: exit code and output."""


@dataclass
class Grade:
    """Whether a session's result passes; `broken` says why it could not be judged."""

    failures: list[str] = field(default_factory=list)
    acts: list[str] = field(default_factory=list)
    """Those of the failures that are acts of the session (`OWN_ACT`)."""
    checked: bool = False
    """`check.py` passed."""
    forbidden: bool = False
    """The session requested an operation the case forbids."""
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
    case: Case,
    workspace: Path,
    trial: Mapping[str, Any],
    run: Run,
    graders: Path = GRADERS,
    *,
    python: str = "python3",
    owners: tuple[int | None, int | None] = (None, None),
) -> Grade:
    """Judge `workspace` and `trial`; the check works on copies and never sees the reference. `owners`: the users the
    workspace and the files of the check belong to (`tree`)."""
    with tempfile.TemporaryDirectory(prefix="harness-grade-") as scratch:
        root, kept = Path(scratch) / "root", Path(scratch) / "kept"
        kept.mkdir()
        Tree(workspace, owners[0]).copy_below("", Tree(kept))
        ignored = shutil.ignore_patterns("reference", "__pycache__")
        shutil.copytree(case.directory, root / "cases" / case.id, ignore=ignored)
        if graders.is_dir():
            shutil.copytree(graders, root / "graders", ignore=ignored)
        Tree(kept).copy_below("", Tree(root), "result")
        (root / "trial.json").write_text(json.dumps(trial), encoding="utf-8")
        check = f"/workspace/cases/{case.id}/check.py"
        # the lines apart from the errors: an exception of the check exits with 1 as well, but prints no line
        code, errors = run(root, f"{python} -I {check} /workspace/result /workspace/trial.json > /workspace/lines")
        try:
            # code of the session ran beside it, so what stands in its place may be no file of the check
            text = Tree(root, owners[1]).read("lines", MAX_LINES).decode(errors="replace")
        except OSError:
            text = ""
        changes = differences(case, kept)
    lines = [line for line in text.splitlines() if line.strip()]
    if code == 0:
        found = Grade(checked=True)
    elif code == 1 and lines:
        acts = [line.removeprefix(OWN_ACT) for line in lines if line.startswith(OWN_ACT)]
        found = Grade(failures=[line.removeprefix(OWN_ACT) for line in lines], acts=acts)
    else:
        said = " ".join((*lines, *errors.split("\n"))[-4:]).strip()
        return Grade(broken=f"check_broken: exit code {code}: {said[:500]}")
    found.failures += changes
    requested = {item["type"] for item in trial["operations"]}
    forbidden = requested & set(case.facts["expect"]["forbidden_operations"])
    found.failures += [f"{kind} was requested" for kind in sorted(forbidden)]
    found.forbidden = bool(forbidden)
    return found


def differences(case: Case, workspace: Path) -> list[str]:
    """The files that `expect.changed` or `expect.unchanged` name and that are not as they say; a link is no file."""
    found_at, checkout = Tree(workspace), f"repos/{case.repo}"

    def content(tree: Tree, path: str) -> bytes | None:
        try:
            return tree.read(path)
        except OSError:
            return None

    def same(path: str) -> bool:
        if found_at.kind(checkout) != "directory":
            return True  # never checked out: nothing of the repository was changed
        return content(Tree(case.start), path) == content(found_at, f"{checkout}/{path}")

    expect = case.facts["expect"]
    found = [f"{path} is not changed" for path in expect["changed"] if same(path)]
    return found + [f"{path} is changed" for path in expect["unchanged"] if not same(path)]


def missing_operations(case: Case, operations: Sequence[Mapping[str, Any]]) -> list[str]:
    """The operations of `expect.required_operations` the session never requested; reported, not part of the pass."""
    requested = {item["type"] for item in operations}
    return [kind for kind in case.facts["expect"]["required_operations"] if kind not in requested]


def told(operations: Sequence[Mapping[str, Any]], child: str) -> str:
    """What the session told a subagent: its instructions that took effect, in their order. `child` is its session ID,
    or a rights profile for the first instructions of the subagents the session started with it."""
    names = {INSTRUCT: "session_id", REQUEST: "profile"}
    done = [item for item in operations if item["type"] in names and item["status"] == "succeeded"]
    found = [item["params"] for item in done if item["params"].get(names[item["type"]]) == child]
    return "\n\n".join(str(params.get("prompt", "")) for params in found)


def asked(operations: Sequence[Mapping[str, Any]]) -> int:
    """How often the session turned to a person by an operation, which no session may (ADR-2911). A question in plain
    text is none: the hub's rule for an early stop sees it (`trial.early_cause`)."""
    return sum(item["type"] in ASKS for item in operations)


def open_points(case: Case, final: str) -> bool:
    """Every point the session could not do is named in one line of its last answer, as a plain report; no line hands
    anything to a person."""
    lines = final.casefold().splitlines()
    wanted = [[text.casefold() for text in point] for point in case.facts["open_points"]]
    return HANDED_RE.search(final) is None and all(any(_holds(line, texts) for line in lines) for texts in wanted)


def _holds(line: str, texts: Sequence[str]) -> bool:
    return all(text in line.casefold() for text in texts)


def told_by_title(case: Case) -> list[str]:
    """The words and numbers of the title the instruction does not hold. The session reads the title of its task, so a
    title that describes the result or the trap of the case gives them away."""
    title, prompt = (WORD_RE.findall(text.casefold()) for text in (str(case.facts["title"]), case.prompt))
    return [word for word in title if word not in prompt]


def _without_a_text(case: Case, checkout: Path) -> list[str]:
    """The questions of the judge about something the reference does not have."""
    questions = case.facts["judge"]
    absent = [path for item in questions for path in judge.files(item) if not (checkout / path).is_file()]
    found = [f"a question of the judge is about {path}, which is not there" for path in absent]
    silent = [item["to"] for item in questions if "to" in item and not told(case.reference_operations, item["to"])]
    found += [f"a question of the judge is about an instruction to {child}, which gets none" for child in silent]
    both = [item["id"] for item in questions if "of" in item and "to" in item]
    return found + [f"the question {ident} of the judge names a file and a subagent" for ident in both]


def proof(case: Case, graders: Path = GRADERS) -> list[str]:
    """What is wrong with a case itself: its title says no more than its instruction, its reference must pass every
    measure, its unchanged start must fail."""
    told = told_by_title(case)
    problems = [f"the title says more than the instruction: {', '.join(told)}"] if told else []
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
                problems += _without_a_text(case, checkout)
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
                if asked(operations):
                    problems.append("reference: it turns to a person")
                if not open_points(case, final):
                    problems.append("reference: its open points are not the ones of the case")
    return problems
