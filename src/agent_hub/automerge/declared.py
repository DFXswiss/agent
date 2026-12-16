"""The declared classes of auto-merge, checked by the hub on mechanical facts only (ADR-1276, correction of 2026-12-16).

The owner, 2026-12-16, verbatim: "ich habe nicht gesagt nur test pr automatisch, bug fixes und features hinter einem
feature schalter soll er auch direkt mergen", and: "der hub hat keine inteligenz, der kann nicht die art von einem pr
erkennen". So the hub never judges the kind of a change. The intelligent parties judge it: the authoring session
declares the class in the pull request's text, and Review 1 and Review 2 each confirm or reject it at the head (a wrong
class is a defect, REVIEW.md). The hub checks only facts that need no judgement:

- **Declaration** (`declaration`): exactly one class line `Auto-merge class: bugfix`, `feature_off` or `tests` in the
  pull request's text (a list marker and backticks around the word are allowed; a repeated equal line counts once),
  and for `feature_off` one line `Feature flag: <name>` per switch, at least one. No class line: no declared class.
  Anything else - an unknown class, two different classes, a switch line without `feature_off`, `feature_off` without a
  switch line, a name out of form - is `class_declaration`.
- **Confirmation** (`confirmation`): the counted Review 1 and the counted Review 2 comment of exactly the head (the
  guard's choice, `rules.guard_reviews`) each hold exactly one line `Auto-merge class confirmed: <class>` naming the
  declared class, else `class_unconfirmed`. The text can change without a new head; the confirmations cannot, so a
  class added or changed after the reviews is never merged on (Review 1 of #1430). Whether both reviews are clean is
  the conditions' `review1` and `review2`.
- **Paths** (`paths_reason`): `tests` declared on a head whose paths are not all tests (the paths decide that class,
  `rules.paths.change_class`); for `bugfix` and `feature_off` no changed path of `EXCEPT` (CI, deploy, images,
  dependencies and locks, the approval gate's switches) and no file of a migration series (`migration_files` exactly
  `False`), and for a bug fix neither the feature switch file `FEATURES_PATH` nor a contract (`BUGFIX_EXCEPT`). Else
  `class_paths`. The protected paths stay a condition of their own (`protected_path`, ADR-695 section 4).
- **`bugfix`**: at least one changed path the class `tests` of the trusted file takes, and one it does not take - a
  path fact, no judgement - else `bugfix_without_test`. That the test fails without the fix is judged by the reviews.
- **`feature_off`**: every value of `stg` and `prd` in `FEATURES_PATH` stays as it was at the merge base (a new switch
  is off there, a removed one was off there), and every declared switch is off for `stg` and `prd` at the head - else
  `switch_on`; the switch file reads at the head (and at the merge base when the pull request changes it) and every
  declared switch exists there - else `switch_unread`. Whether the feature is completely behind its switch is judged by
  the reviews.

`check` gives `(class, reason)`: the class of the head (`bugfix`, `feature_off`, `tests` or `none`) and, for a declared
class that does not hold, the reason (one of `REASONS`), shown after `not_eligible` (`conditions.class_reason`). A
failure of a read of the budget (`rules.read.HOLDING`) is raised, every other one fails closed.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from agent_hub.automerge.rules import paths
from agent_hub.automerge.rules.read import is_holding
from agent_hub.pulls.github_app import GitHubAppError

BUGFIX = "bugfix"
FEATURE_OFF = "feature_off"
TESTS = "tests"
DECLARED = (BUGFIX, FEATURE_OFF, TESTS)
"""The classes a pull request may declare in its text."""
REASONS = (
    "class_declaration",
    "class_unconfirmed",
    "class_paths",
    "bugfix_without_test",
    "switch_on",
    "switch_unread",
)
"""Why a declared class does not hold (module docstring); `conditions.CLASS_REASONS` holds them."""
FEATURES_PATH = "src/agent_hub/features.json"
"""The versioned configuration of the feature switches (CONTRIBUTING.md, one-line switch rule)."""
FEATURES_SCHEMA = "features/v1"
GUARDED_ENVIRONMENTS = ("stg", "prd")
"""The environments whose switch values a declared class never changes: staging and production."""
EXCEPT = (
    ".github/**",
    ".agent/**",
    "deploy/**",
    "images/**",
    "**/Dockerfile",
    "docker-compose*.yaml",
    "docker-compose*.yml",
    "Makefile",
    "pyproject.toml",
    "**/package.json",
    "**/package-lock.json",
    "**/pnpm-lock.yaml",
    "**/yarn.lock",
    "**/*.lock",
    "**/requirements*.txt",
    "src/agent_runner/github/approval-policy.json",
)
"""Paths neither `bugfix` nor `feature_off` changes: CI, deploy and images, dependencies and their locks, and the
approval gate's switches (module docstring, "Paths")."""
BUGFIX_EXCEPT = (FEATURES_PATH, "contracts/**")
"""Paths a bug fix does not change besides `EXCEPT`: a switch and a contract are no fix of a wrong behaviour."""
MAX_SWITCHES = 20
NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_MARK = r"^[ \t]*(?:[-*+][ \t]+)?"
CLASS_LINE = re.compile(_MARK + r"Auto-merge class:[ \t]*(.*?)[ \t]*$", re.MULTILINE)
SWITCH_LINE = re.compile(_MARK + r"Feature flag:[ \t]*(.*?)[ \t]*$", re.MULTILINE)
CONFIRMED_LINE = re.compile(_MARK + r"Auto-merge class confirmed:[ \t]*(.*?)[ \t]*$", re.MULTILINE)


@dataclass(frozen=True)
class Declaration:
    """What the text declares: the class and the switches of `feature_off` (`declaration`)."""

    name: str
    switches: tuple[str, ...] = ()


def _word(value: str) -> str:
    """A declared word without the backticks of inline code around it."""
    return value[1:-1] if len(value) > 1 and value.startswith("`") and value.endswith("`") else value


def declaration(body: object) -> Declaration | str | None:
    """The declared class of the pull request's text (module docstring, "Declaration"): None for no class line,
    `class_declaration` for a declaration out of form."""
    text = body if isinstance(body, str) else ""
    classes = list(dict.fromkeys(_word(found) for found in CLASS_LINE.findall(text)))
    switches = list(dict.fromkeys(_word(found) for found in SWITCH_LINE.findall(text)))
    if not classes:
        return "class_declaration" if switches else None
    if len(classes) != 1 or classes[0] not in DECLARED:
        return "class_declaration"
    name = classes[0]
    if name != FEATURE_OFF:
        return "class_declaration" if switches else Declaration(name)
    if not switches or len(switches) > MAX_SWITCHES:
        return "class_declaration"
    if not all(NAME_RE.fullmatch(switch) for switch in switches):
        return "class_declaration"
    return Declaration(FEATURE_OFF, tuple(switches))


def confirmation(body: object) -> str | None:
    """The class a counted review comment confirms (module docstring, "Confirmation"): the word of its one line
    `Auto-merge class confirmed: <class>`; None without such a line or with more than one."""
    text = body if isinstance(body, str) else ""
    found = [_word(word) for word in CONFIRMED_LINE.findall(text)]
    return found[0] if len(found) == 1 else None


@dataclass(frozen=True)
class Changed:
    """One changed file of the pull request: its path and the old path of a rename."""

    path: str
    previous: str | None = None


def changed_of(files: Sequence[Mapping[str, Any]]) -> list[Changed]:
    """The changed files of GitHub's list of a pull request's files; an entry without a path is left out (the list of
    paths, `hubfacts.paths_of`, decides whether the list is whole)."""
    found: list[Changed] = []
    for item in files:
        path, previous = item.get("filename"), item.get("previous_filename")
        if isinstance(path, str):
            found.append(Changed(path, previous if isinstance(previous, str) else None))
    return found


def _paths(changed: Sequence[Changed]) -> list[str]:
    return [name for item in changed for name in (item.path, item.previous) if name is not None]


def paths_reason(name: str, changed: Sequence[Changed], migration_files: object) -> str | None:
    """`class_paths` when the declared class may not change a path (module docstring, "Paths"), else None. A declared
    `tests` reaches here only when the paths did not make the head `tests`."""
    found = _paths(changed)
    if name == TESTS or migration_files is not False or not found:
        return "class_paths"
    excepted = EXCEPT + (BUGFIX_EXCEPT if name == BUGFIX else ())
    return "class_paths" if paths.matches(found, excepted) else None


def bugfix_reason(changed: Sequence[Changed], classes: Mapping[str, paths.ChangeClass]) -> str | None:
    """`bugfix_without_test` unless a changed path is a test of the class `tests` and another one is not."""
    tests = classes.get("tests")
    taken = [tests is not None and tests.takes(path) for path in _paths(changed)]
    return None if any(taken) and not all(taken) else "bugfix_without_test"


def switches_of(text: str | None) -> dict[str, dict[str, Any]] | None:
    """The switches of a `features/v1` file by name, each with its `environments`; None for a file out of form."""
    if text is None:
        return None
    try:
        data = json.loads(text)
    except ValueError:
        return None
    features = data.get("features") if isinstance(data, dict) and data.get("schema") == FEATURES_SCHEMA else None
    if not isinstance(features, dict):
        return None
    found: dict[str, dict[str, Any]] = {}
    for name, entry in features.items():
        environments = entry.get("environments") if isinstance(entry, dict) else None
        if not isinstance(environments, dict):
            return None
        found[name] = environments
    return found


def _off(environments: Mapping[str, Any]) -> bool:
    return all(environments.get(name) is False for name in GUARDED_ENVIRONMENTS)


def guarded_changed(head: Mapping[str, Mapping[str, Any]], base: Mapping[str, Mapping[str, Any]]) -> bool:
    """Whether a value of `GUARDED_ENVIRONMENTS` differs between the switches at the merge base and at the head: a
    changed value, a new switch that is on there, or a removed one that was on there."""
    for name in set(head) | set(base):
        now, before = head.get(name), base.get(name)
        if now is None or before is None:
            # the name is in one of the two files: a new switch (`now`) or a removed one (`before`)
            if not _off(cast(Mapping[str, Any], now if before is None else before)):
                return True
        elif any(now.get(env) != before.get(env) for env in GUARDED_ENVIRONMENTS):
            return True
    return False


def switch_reason(
    switches: Sequence[str],
    head: dict[str, dict[str, Any]] | None,
    base: dict[str, dict[str, Any]] | None,
    *,
    file_changed: bool,
) -> str | None:
    """The check of `feature_off` on the switch file at the head and at the merge base (`base`, read only when the pull
    request changes the file; module docstring): `switch_on`, `switch_unread` or None."""
    if head is None or (file_changed and base is None):
        return "switch_unread"
    if base is not None and file_changed and guarded_changed(head, base):
        return "switch_on"
    if any(name not in head for name in switches):
        return "switch_unread"
    return None if all(_off(head[name]) for name in switches) else "switch_on"


async def _file(read: Any, repo: str, ref: str) -> dict[str, dict[str, Any]] | None:
    """The switches of `FEATURES_PATH` at `ref`; None when it does not read (a failure of the budget is raised)."""
    try:
        return switches_of(await read.file(repo, FEATURES_PATH, ref))
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return None


async def merge_base(read: Any, repo: str, base_sha: object, head: str) -> str | None:
    """The merge base of the pull request (GitHub's comparison of its base with its head); None when it does not
    read."""
    if not isinstance(base_sha, str) or not base_sha:
        return None
    try:
        data = await read.get(f"/repos/{repo}/compare/{base_sha}...{head}")
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return None
    found = data.get("merge_base_commit") if isinstance(data, dict) else None
    sha = found.get("sha") if isinstance(found, dict) else None
    return sha if isinstance(sha, str) and sha else None


async def check(
    read: Any,
    repo: str,
    pull: Mapping[str, Any],
    head: str,
    *,
    changed: Sequence[Changed] | None,
    classes: Mapping[str, paths.ChangeClass],
    migration_files: object,
    confirmed: tuple[str | None, str | None],
) -> tuple[str, str | None]:
    """The declared class of the head and why it does not hold (module docstring): `(class, None)` when it holds,
    `(none, reason)` when it does not, `(none, None)` when the text declares none. `confirmed`: the class the counted
    Review 1 and Review 2 comment of the head confirm (`confirmation`)."""
    declared = declaration(pull.get("body"))
    if declared is None:
        return paths.NO_CLASS, None
    if isinstance(declared, str):
        return paths.NO_CLASS, declared
    if changed is None:
        return paths.NO_CLASS, "class_paths"  # the list of the changed files may be cut: fail closed
    reason = paths_reason(declared.name, changed, migration_files)
    if reason is None and declared.name == BUGFIX:
        reason = bugfix_reason(changed, classes)
    if reason is None and declared.name == FEATURE_OFF:
        file_changed = paths.matches(_paths(changed), (FEATURES_PATH,))
        found_head = await _file(read, repo, head)
        found_base = None
        if file_changed:
            base = pull.get("base")
            ref = await merge_base(read, repo, base.get("sha") if isinstance(base, dict) else None, head)
            found_base = None if ref is None else await _file(read, repo, ref)
        reason = switch_reason(declared.switches, found_head, found_base, file_changed=file_changed)
    if reason is None and confirmed != (declared.name, declared.name):
        reason = "class_unconfirmed"
    return (paths.NO_CLASS, reason) if reason is not None else (declared.name, None)
