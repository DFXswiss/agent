"""Paths for auto-merge (ADR-1316 P5): the `gitignore`-like globs of the protected paths (ADR-695 section 4) and the
classes of the trusted `.github/auto-merge.json` - copies of `agent_runner.github.automerge` (`_glob`, `matches`,
`ChangeClass`, `parse_classes`, `change_class`), compared by `tests/platform/hub/automerge/rules/test_rules_parity.py`.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

CLASSES_SCHEMA = "auto-merge/v1"
CLASS_NAMES = ("markdown", "tests")
NO_CLASS = "none"
MAX_CLASS_PATTERNS = 64
CLASS_PATTERN_RE = re.compile(r"^[ -~]{1,255}$")


def glob(pattern: str) -> re.Pattern[str]:
    """A `gitignore`-like pattern: `**/` any directories, `**` anything, `*` and `?` within one segment; a pattern
    without a slash matches in every directory, a directory's pattern also what lies below it. A line break in a file
    name is a character like any other (`re.DOTALL`; the device's original left such a name out)."""
    text = pattern.strip("/") if pattern.strip("/") else pattern
    found = [] if "/" in text else ["(?:.*/)?"]
    index = 0
    while index < len(text):
        if text.startswith("**/", index):
            found.append("(?:.*/)?")
            index += 3
        elif text.startswith("**", index):
            found.append(".*")
            index += 2
        elif text[index] == "*":
            found.append("[^/]*")
            index += 1
        elif text[index] == "?":
            found.append("[^/]")
            index += 1
        else:
            found.append(re.escape(text[index]))
            index += 1
    return re.compile("".join(found) + "(?:/.*)?", re.DOTALL)


def matches(paths: Iterable[str], patterns: Iterable[str]) -> bool:
    """Whether a path matches one of the patterns (`glob`)."""
    compiled = [glob(pattern) for pattern in patterns]
    return any(found.fullmatch(path) for path in paths for found in compiled)


RULES_DIR = "rules/"
RULES_FILES = frozenset({"CONTRIBUTING.md", "REVIEW.md", "AGENTS.md"})
"""The rules documents of every repository (ADR-4767): every file below the top-level directory `RULES_DIR` and exactly
these files of the root. A definition of the method, no setting: no repository and no organization changes it."""
RULES_NONE, RULES_ONLY, RULES_MIXED = "none", "only", "mixed"


def rules_document(path: str) -> bool:
    """`path` is a rules document (`RULES_FILES`), compared letter by letter as git names files."""
    return path in RULES_FILES or path.startswith(RULES_DIR)


def rules_files(paths: Iterable[str] | None) -> str | None:
    """What the changed `paths` - with the old one of a rename - are of rules documents: `RULES_NONE`, `RULES_ONLY` or
    `RULES_MIXED` with other files; None (not known) for a list that may be cut or does not read."""
    if paths is None:
        return None
    kinds = {rules_document(path) for path in paths}
    if True not in kinds:
        return RULES_NONE
    return RULES_MIXED if False in kinds else RULES_ONLY


@dataclass(frozen=True)
class ChangeClass:
    """One class of `.github/auto-merge.json`: the globs a path must match and those it must not."""

    paths: tuple[str, ...]
    except_: tuple[str, ...] = ()

    def takes(self, path: str) -> bool:
        return matches((path,), self.paths) and not matches((path,), self.except_)


def _patterns(value: object, *, low: int) -> tuple[str, ...]:
    if not isinstance(value, list) or not low <= len(value) <= MAX_CLASS_PATTERNS:
        raise ValueError("patterns out of form")
    if not all(isinstance(item, str) and CLASS_PATTERN_RE.fullmatch(item) for item in value):
        raise ValueError("pattern out of form")
    if len(set(value)) != len(value):
        raise ValueError("duplicate pattern")
    return tuple(value)


def parse_classes(text: str) -> dict[str, ChangeClass]:
    """The classes of a `.github/auto-merge.json`; `ValueError` for a file out of form."""
    data = json.loads(text)
    if not isinstance(data, dict) or set(data) - {"schema", "classes"} or data.get("schema") != CLASSES_SCHEMA:
        raise ValueError("not an auto-merge/v1 file")
    raw = data.get("classes", {})
    if not isinstance(raw, dict) or set(raw) - set(CLASS_NAMES):
        raise ValueError("unknown class")
    found: dict[str, ChangeClass] = {}
    for name, entry in raw.items():
        if not isinstance(entry, dict) or "paths" not in entry or set(entry) - {"paths", "except"}:
            raise ValueError("class out of form")
        found[name] = ChangeClass(_patterns(entry["paths"], low=1), _patterns(entry.get("except", []), low=0))
    return found


def change_class(paths: list[str] | None, classes: Mapping[str, ChangeClass]) -> str:
    """The class of every changed path: the first of `CLASS_NAMES` that takes each path, `markdown` only for `.md`
    files; `NO_CLASS` for no path, a list that may be cut or does not read, or no such class."""
    if not paths:
        return NO_CLASS
    for name in CLASS_NAMES:
        found = classes.get(name)
        if found is None or (name == "markdown" and not all(path.endswith(".md") for path in paths)):
            continue
        if all(found.takes(path) for path in paths):
            return name
    return NO_CLASS
