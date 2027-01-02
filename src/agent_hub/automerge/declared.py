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

**Layouts** (ADR-1276, addendum of 2026-12-21): where the switches live is a constant of this module, chosen by the
repository (`LAYOUTS`, under every name it has or had, `agent_hub.repo_names`), never by a file of the pull request.
Every repository has the layout
`features/v1` above (`FEATURES_PATH`, snake_case names), except DFXswiss/app with the layout `app`: camelCase names,
one flat JSON object of booleans per environment (`APP_STG_PATH`, `APP_PRD_PATH`, both naming the same switches, no
duplicate key), read through `APP_NAMES_PATH`, which a declared class changes only inside its list
`FEATURE_FLAG_NAMES` (`names_reason`); the build and its configuration - every file of `scripts/`, `.env*` files and
every file at the top of the repository but a Markdown file (`config-overrides.js`, `tsconfig*.json`, `package.json`,
...) - are paths no declared class changes, nor a file the build could resolve in place of a switch file or of
`APP_NAMES_PATH` (`src/config/feature-flags.js`, `.mjs`, `.web.ts`, `src/config/feature-flags/index.ts`, a file below
`src/config/features/` that is not a `.json` file there; `Layout.shadows`), and a bug fix changes no switch file and
not `APP_NAMES_PATH`. The app is also built on file systems without case, so these path rules hold without case, and
only the exact lower-case paths pass `Layout.shadows_allowed` (`src/config/features/Prd.json` is refused).
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, cast

from agent_hub import repo_names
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

APP_STG_PATH = "src/config/features/stg.json"
APP_PRD_PATH = "src/config/features/prd.json"
APP_NAMES_PATH = "src/config/feature-flags.ts"
"""DFXswiss/app: the switch files of staging and production, and the module that chooses an environment's file and
lists the switches (`FEATURE_FLAG_NAMES`; CONTRIBUTING.md of DFXswiss/app)."""
APP_NAME_RE = re.compile(r"[a-z][A-Za-z0-9]{0,63}")
APP_NAMES_START = "export const FEATURE_FLAG_NAMES = ["
APP_NAMES_END = "] as const;"
APP_NAMES_ENTRY = re.compile(r"[ \t]*'[a-z][A-Za-z0-9]{0,63}',(?:[ \t]*//[^\r\n\u2028\u2029]*)?")
"""One line of the list `FEATURE_FLAG_NAMES`: a name and an optional line comment that no JavaScript line terminator
ends early."""


@dataclass(frozen=True)
class Layout:
    """Where the switches of a repository live (module docstring, "Layouts")."""

    name: str
    name_re: re.Pattern[str]
    switch_paths: tuple[str, ...]
    """The files of the guarded values; a change of one reads them at the merge base too."""
    names_path: str | None = None
    """A file a declared class changes only inside its list of switch names (`names_reason`)."""
    except_: tuple[str, ...] = ()
    """Paths no declared class changes besides `EXCEPT`."""
    shadows: tuple[str, ...] = ()
    """Paths no declared class changes unless they also match `shadows_allowed`: files the build could resolve in
    place of the switch files or of `names_path`."""
    shadows_allowed: tuple[str, ...] = ()
    """The exact paths of `shadows` a declared class may change: matched with their case, and only in lower case."""
    casefold: bool = False
    """Whether the path rules hold without case: the repository is also built on a file system without case, where a
    case variant is the same file."""
    root_files: bool = False
    """Whether no declared class changes a file at the top of the repository other than a Markdown file (the build's
    configuration lives there)."""
    bugfix_except: tuple[str, ...] = ()
    """Paths a bug fix does not change besides `EXCEPT` and `BUGFIX_EXCEPT`."""


FEATURES_V1 = Layout("features/v1", NAME_RE, (FEATURES_PATH,))
APP = Layout(
    "app",
    APP_NAME_RE,
    (APP_STG_PATH, APP_PRD_PATH),
    names_path=APP_NAMES_PATH,
    except_=("scripts/**", ".env*"),
    shadows=("src/config/feature-flags*", "src/config/feature-flags/**", "src/config/features/**"),
    shadows_allowed=(APP_NAMES_PATH, "src/config/features/*.json"),
    casefold=True,
    root_files=True,
    bugfix_except=("src/config/features/**", APP_NAMES_PATH),
)
LAYOUTS = {"dfxswiss/app": APP}
"""The repositories, by full name without case, whose switches do not have the layout `features/v1`."""


def layout_of(repo: str) -> Layout:
    """The layout of the repository's switches: `LAYOUTS`, else `features/v1`."""
    return repo_names.entry(LAYOUTS, repo) or FEATURES_V1


@dataclass(frozen=True)
class Declaration:
    """What the text declares: the class and the switches of `feature_off` (`declaration`)."""

    name: str
    switches: tuple[str, ...] = ()


def _word(value: str) -> str:
    """A declared word without the backticks of inline code around it."""
    return value[1:-1] if len(value) > 1 and value.startswith("`") and value.endswith("`") else value


def declaration(body: object, name_re: re.Pattern[str] = NAME_RE) -> Declaration | str | None:
    """The declared class of the pull request's text (module docstring, "Declaration"): None for no class line,
    `class_declaration` for a declaration out of form; `name_re` is the form of a switch name of the layout."""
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
    if not all(name_re.fullmatch(switch) for switch in switches):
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


def paths_reason(
    name: str, changed: Sequence[Changed], migration_files: object, layout: Layout = FEATURES_V1
) -> str | None:
    """`class_paths` when the declared class may not change a path (module docstring, "Paths" and "Layouts"), else
    None. A declared `tests` reaches here only when the paths did not make the head `tests`."""
    found = _paths(changed)
    if name == TESTS or migration_files is not False or not found:
        return "class_paths"
    folded = [path.casefold() for path in found] if layout.casefold else found
    if layout.root_files and any("/" not in path and not path.endswith(".md") for path in folded):
        return "class_paths"
    for path, fold in zip(found, folded, strict=True):
        allowed = path == fold and paths.matches((path,), layout.shadows_allowed)
        if paths.matches((fold,), layout.shadows) and not allowed:
            return "class_paths"
    excepted = EXCEPT + layout.except_ + (BUGFIX_EXCEPT + layout.bugfix_except if name == BUGFIX else ())
    if paths.matches(found, excepted):
        return "class_paths"
    if layout.casefold and paths.matches(folded, tuple(pattern.casefold() for pattern in excepted)):
        return "class_paths"
    return None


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


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """A JSON object without a repeated key: a repeated key is ambiguous, so the file does not read."""
    found = dict(pairs)
    if len(found) != len(pairs):
        raise ValueError("repeated key")
    return found


def app_flags_of(text: str | None) -> dict[str, bool] | None:
    """The switches of one environment's file of the layout `app`: a JSON object of names of `APP_NAME_RE` with
    `true` or `false` and no repeated key; None for a file out of form."""
    if text is None:
        return None
    try:
        data = json.loads(text, object_pairs_hook=_unique)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    if not all(APP_NAME_RE.fullmatch(name) and isinstance(value, bool) for name, value in data.items()):
        return None
    return cast(dict[str, bool], data)


def app_switches_of(stg: str | None, prd: str | None) -> dict[str, dict[str, Any]] | None:
    """The switches of the layout `app` by name, each with its `stg` and `prd` value, the shape of `switches_of`; None
    when a file is out of form or the two files do not name the same switches."""
    staging, production = app_flags_of(stg), app_flags_of(prd)
    if staging is None or production is None or set(staging) != set(production):
        return None
    return {name: {"stg": staging[name], "prd": production[name]} for name in staging}


def names_outside(text: str) -> list[str] | None:
    """The lines of `APP_NAMES_PATH` outside its list `FEATURE_FLAG_NAMES` (with the opening and the closing line);
    None when the list is not there exactly once or a line inside it is no entry `APP_NAMES_ENTRY`."""
    lines = text.split("\n")
    starts = [index for index, line in enumerate(lines) if line == APP_NAMES_START]
    if len(starts) != 1:
        return None
    start = starts[0]
    end = next((index for index in range(start + 1, len(lines)) if lines[index] == APP_NAMES_END), None)
    if end is None or not all(APP_NAMES_ENTRY.fullmatch(line) for line in lines[start + 1 : end]):
        return None
    return lines[: start + 1] + lines[end:]


def names_reason(head: str | None, base: str | None) -> str | None:
    """A changed `APP_NAMES_PATH` (module docstring, "Layouts"): `switch_unread` when it does not read at the head or
    the merge base, `class_paths` when it changes outside its list of switch names or the list is out of form."""
    if head is None or base is None:
        return "switch_unread"
    now, before = names_outside(head), names_outside(base)
    return None if now is not None and now == before else "class_paths"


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


async def _text(read: Any, repo: str, path: str, ref: str) -> str | None:
    """The text of `path` at `ref`; None when it does not read (a failure of the budget is raised)."""
    try:
        found = await read.file(repo, path, ref)
    except GitHubAppError as error:
        if is_holding(error):
            raise
        return None
    return found if isinstance(found, str) else None


async def _file(read: Any, repo: str, ref: str, layout: Layout = FEATURES_V1) -> dict[str, dict[str, Any]] | None:
    """The switches of the layout at `ref`; None when they do not read (a failure of the budget is raised)."""
    if layout is APP:
        stg = await _text(read, repo, APP_STG_PATH, ref)
        prd = None if stg is None else await _text(read, repo, APP_PRD_PATH, ref)
        return app_switches_of(stg, prd)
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


async def _feature_reason(
    read: Any,
    repo: str,
    pull: Mapping[str, Any],
    head: str,
    *,
    switches: Sequence[str],
    changed: Sequence[Changed],
    layout: Layout,
) -> str | None:
    """The check of `feature_off` on the switches of the layout at the head and, when the pull request changes a switch
    file or the list of names, at the merge base (module docstring): `switch_on`, `switch_unread`, `class_paths` or
    None."""
    found = _paths(changed)
    file_changed = paths.matches(found, layout.switch_paths)
    names_changed = layout.names_path is not None and paths.matches(found, (layout.names_path,))
    found_head = await _file(read, repo, head, layout)
    ref = None
    if file_changed or names_changed:
        base = pull.get("base")
        ref = await merge_base(read, repo, base.get("sha") if isinstance(base, dict) else None, head)
    found_base = None if ref is None or not file_changed else await _file(read, repo, ref, layout)
    if names_changed and layout.names_path is not None:
        names = names_reason(
            await _text(read, repo, layout.names_path, head),
            None if ref is None else await _text(read, repo, layout.names_path, ref),
        )
        if names is not None:
            return names
    return switch_reason(switches, found_head, found_base, file_changed=file_changed)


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
    layout = layout_of(repo)
    declared = declaration(pull.get("body"), layout.name_re)
    if declared is None:
        return paths.NO_CLASS, None
    if isinstance(declared, str):
        return paths.NO_CLASS, declared
    if changed is None:
        return paths.NO_CLASS, "class_paths"  # the list of the changed files may be cut: fail closed
    reason = paths_reason(declared.name, changed, migration_files, layout)
    if reason is None and declared.name == BUGFIX:
        reason = bugfix_reason(changed, classes)
    if reason is None and declared.name == FEATURE_OFF:
        reason = await _feature_reason(
            read, repo, pull, head, switches=declared.switches, changed=changed, layout=layout
        )
    if reason is None and confirmed != (declared.name, declared.name):
        reason = "class_unconfirmed"
    return (paths.NO_CLASS, reason) if reason is not None else (declared.name, None)
