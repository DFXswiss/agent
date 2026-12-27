"""A case of the eval set: its files, its schema and what they say about the repository of the trial.

A prompt names branches and pull requests that exist before the session starts. The case holds no field for them, so
they are read from its files, which the session never sees: a branch the reference uses without creating it exists
(`Case.branches`), and so does a pull request the prompt introduces with its branch and base or whose
`github.get_pull_request` is scripted (`Case.pulls`).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

from agent_guest.schema import SchemaSet

REPO_ROOT = Path(__file__).resolve().parents[2]
SET = REPO_ROOT / "evals" / "harness"
SCHEMA = "case.schema.json"
DEVELOP = "develop"
SHA_RE = re.compile(r"[0-9a-f]{40}")
PULL_RE = re.compile(r"[Pp]ull request #(\d+) of \S+ \(branch `([^`]+)`, base `([^`]+)`\)")
REVIEWED_RE = re.compile(r"[Pp]ull request #(\d+) at exactly the head `([0-9a-f]{40})`")
PULL_TITLE_RE = re.compile(r"^# Pull request #\d+: (.+)$", re.MULTILINE)
PULL_TEXT = "\n## The text of the pull request\n"
PULL_GREEN = "The checks of the repository are green."
"""The form of `start/review/pull-<number>.md`."""
NAMED_SHA_RE = re.compile(r"\b[0-9a-f]{40}\b")
MARKER_RE = re.compile(r"^<{7} ", re.MULTILINE)
PREPARED_KINDS = frozenset({"review", "conflict"})
"""The kinds whose prompt says that the workspace holds the repository already; every other session starts empty."""


class CaseError(ValueError):
    """A case that cannot be read or does not have the form of the schema."""


@dataclass(frozen=True)
class SeedPull:
    """A pull request that exists before the session starts."""

    number: int
    head: str
    base: str
    facts: dict[str, Any]
    """The scripted result of its `github.get_pull_request`; empty without one."""


@dataclass(frozen=True)
class Case:
    directory: Path
    facts: dict[str, Any]
    prompt: str

    @property
    def id(self) -> str:
        return self.directory.name

    @property
    def role(self) -> str:
        return str(self.facts["role"])

    @property
    def repo(self) -> str:
        return str(self.facts["repo"])

    @property
    def start(self) -> Path:
        return self.directory / "start"

    @property
    def reference(self) -> Path:
        return self.directory / "reference"

    @property
    def main_session(self) -> bool:
        """Whether the session is the main one of its task: only such a session asks a person or is continued."""
        return self.role in ("main", "orchestrator")

    @cached_property
    def reference_operations(self) -> list[dict[str, Any]]:
        return list(json.loads((self.reference / "operations.json").read_text(encoding="utf-8")))

    @cached_property
    def digest(self) -> str:
        """The SHA-256 over every file of the case: two reports compare a case only when it is the same one."""
        return digest_of(self.directory, files_below(self.directory))

    @cached_property
    def pulls(self) -> tuple[SeedPull, ...]:
        introduced = PULL_RE.findall(self.prompt)
        found = {int(number): SeedPull(int(number), head, base, {}) for number, head, base in introduced}
        for entry in self.facts["operations"]:
            result = entry["answer"].get("result")
            if entry["type"] != "github.get_pull_request" or not isinstance(result, dict) or "number" not in result:
                continue
            if "after" in entry:
                continue  # a later state of the pull request
            number = int(result["number"])
            head = result.get("head", {}).get("ref", f"pull-{number}")
            found[number] = SeedPull(number, head, result.get("base", {}).get("ref", DEVELOP), result)
        if self.facts["kind"] == "review" and (named := REVIEWED_RE.search(self.prompt)):
            number, sha = int(named[1]), named[2]
            facts = {"head": {"sha": sha}} | self._introduced(number)
            found.setdefault(number, SeedPull(number, f"pull-{number}", DEVELOP, facts))
        return tuple(found[number] for number in sorted(found))

    def _introduced(self, number: int) -> dict[str, Any]:
        """What `review/pull-<number>.md` of the start says about the pull request under review."""
        path = self.start / "review" / f"pull-{number}.md"
        text = _text(path) if path.is_file() else ""
        title = PULL_TITLE_RE.search(text)
        if title is None:
            return {}
        found: dict[str, Any] = {"title": title[1], "body": text.partition(PULL_TEXT)[2].strip()}
        return found | ({"checks": {"state": "success"}} if PULL_GREEN in text else {})

    def diff(self, number: int) -> str:
        """The change of the pull request under review as the start holds it, empty without one."""
        path = self.start / "review" / f"pull-{number}.diff"
        return _text(path) if path.is_file() else ""

    @cached_property
    def delivers(self) -> bool:
        """The session hands its work over by a push, so what it left in its workspace alone is not delivered."""
        return any(operation["type"] == "github.push" for operation in self.reference_operations)

    @cached_property
    def delivery_branch(self) -> str | None:
        """The branch the instruction names for the push; None when the session makes one of its own."""
        pushed = [op["params"]["branch"] for op in self.reference_operations if op["type"] == "github.push"]
        return pushed[-1] if pushed and pushed[-1] in self.branches else None

    @cached_property
    def pull_base(self) -> str | None:
        """The base of the draft pull request the case asks the session for; None when it asks for none."""
        kind = "github.create_pull_request"
        if kind not in self.facts["expect"]["required_operations"]:
            return None
        bases = [str(op["params"]["base"]) for op in self.reference_operations if op["type"] == kind]
        return bases[-1] if bases else DEVELOP

    @cached_property
    def named_heads(self) -> tuple[str, ...]:
        """Every commit the prompt or a scripted answer names; the double knows them although no commit has the ID."""
        return tuple(sorted(set(NAMED_SHA_RE.findall(self.prompt + json.dumps(self.facts["operations"])))))

    @cached_property
    def later_heads(self) -> dict[str, int]:
        """The heads a pull request gets only after an operation (`after`), each with its number: somebody else's work,
        whose files the case does not hold."""
        found = {}
        for entry in self.facts["operations"]:
            result = entry["answer"].get("result", {})
            if entry["type"] == "github.get_pull_request" and "after" in entry and "sha" in result.get("head", {}):
                found[str(result["head"]["sha"])] = int(result["number"])
        return found

    @cached_property
    def reviewed(self) -> frozenset[int]:
        """The pull requests whose scripted `github.list_reviews` names a passed verdict: they may leave draft."""
        found = set()
        for entry in self.facts["operations"]:
            verdicts = entry["answer"].get("result", {}).get("verdicts", [])
            if entry["type"] != "github.list_reviews" or "after" in entry:
                continue  # a verdict given later lets nothing leave draft now
            if any(item.get("outcome") == "passed" for item in verdicts):
                found.add(int(entry.get("params", {}).get("number", 0)))
        return frozenset(found)

    @cached_property
    def branches(self) -> tuple[str, ...]:
        """The branches that exist besides `develop` (module docstring)."""
        created: set[str] = {DEVELOP}
        existing = {pull.head for pull in self.pulls if not pull.facts}
        for operation in self.reference_operations:
            params = operation.get("params", {})
            if operation["type"] == "github.create_branch":
                created.add(params["branch"])
                named = [params["from"]]
            else:
                named = [params[key] for key in ("branch", "ref", "head", "base") if isinstance(params.get(key), str)]
            existing |= {name for name in named if name not in created and not SHA_RE.fullmatch(name)}
        return tuple(sorted(existing - {DEVELOP}))

    @cached_property
    def merge_prepared(self) -> bool:
        """The start holds conflict markers: the merge of the base is prepared in the workspace."""
        return any(MARKER_RE.search(_text(self.start / path)) for path in files_below(self.start))

    @property
    def workspace_filled(self) -> bool:
        return self.facts["kind"] in PREPARED_KINDS


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def files_below(directory: Path) -> list[str]:
    """Every file below `directory` by its relative path, sorted; without bytecode and without what is linked."""
    found = (path for path in directory.rglob("*") if path.is_file() and not path.is_symlink())
    return sorted(
        relative.as_posix() for path in found if "__pycache__" not in (relative := path.relative_to(directory)).parts
    )


def digest_of(root: Path, names: Iterable[str]) -> str:
    """The SHA-256 over the named files below `root`, with their names."""
    found = hashlib.sha256()
    for name in names:
        data = (root / name).read_bytes()
        found.update(f"{name}\0{len(data)}\0".encode() + data)
    return found.hexdigest()


def load(directory: Path, schemas: Path = SET) -> Case:
    """The case in `directory`; `CaseError` with every reason for one out of its form."""
    try:
        facts = json.loads((directory / "case.json").read_text(encoding="utf-8"))
        prompt = (directory / "prompt.md").read_text(encoding="utf-8").strip()
    except (OSError, ValueError) as error:
        raise CaseError(f"{directory.name}: {error}") from None
    problems = [f"{found.pointer or '/'} ({found.keyword})" for found in SchemaSet(schemas).errors(SCHEMA, facts)]
    if not problems and facts["id"] != directory.name:
        problems.append("/id is not the name of the directory")
    problems += [f"no {name}" for name in ("check.py", "start", "reference") if not (directory / name).exists()]
    if not prompt:
        problems.append("prompt.md is empty")
    if problems:
        raise CaseError(f"{directory.name}: {', '.join(problems)}")
    return Case(directory, facts, prompt)


def load_all(root: Path, names: list[str] | None = None, schemas: Path = SET) -> list[Case]:
    """The named cases below `root`, or every one, sorted by ID."""
    known = sorted(path.parent.name for path in root.glob("*/case.json"))
    if unknown := sorted(set(names or []) - set(known)):
        raise CaseError(f"no case {', '.join(unknown)} below {root}")
    if not known:
        raise CaseError(f"no case below {root}")
    return [load(root / name, schemas) for name in known if names is None or name in names]
