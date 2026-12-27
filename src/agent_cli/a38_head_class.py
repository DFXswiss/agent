"""What a new head of a pull request changed since its last reviewed head (A38, ADR-1193).

A head is classified against a reviewed head of the same pull request from the commits alone:

- ``same``: the reviewed head is the head.
- ``markdown``: every file changed between the two ends with ``.md`` (the markdown-only rule A38 already knows).
- ``merge``: the head's own line after the reviewed head holds only merges of the base branch, and commits that
  change only ``.md`` files. A merge counts when its second parent is in the base branch and the merge changed no
  file that the branch had not changed itself before it: the only content it adds of its own is the resolution of
  files both sides changed. Such a head needs one reduced review of the merge's effect, not two full runs.
- ``full``: anything else, and every fact that cannot be read (fail closed).

The guard decides with ``GitHubReader`` (`a38_review.evaluate_review_gate`); the reviewer's start text is made with
``GitReader`` on a local clone (``agent a38 review-scope``). Both run the same ``classify``.

While the review records decide (``--records``), no class keeps an earlier review: a head whose line holds nothing but
merges of the base gets Review 1 and Review 2 each as a reduced review of the conflict resolutions, and every other
later head the full review (``reviewed_class``, ADR-3099). The base of the clone must also still hold the base commit
named for the review and the newest one proved since (``--reviewed-base``, ``--base-tip``, ``_same_base``):
without that proof the class is ``full``.
"""

from __future__ import annotations

import argparse
import ast
import json
import posixpath
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .a38_errors import is_rate_limit_error
from .readme_only import github_file_paths, is_markdown_path

SAME, MARKDOWN, MERGE, FULL = "same", "markdown", "merge", "full"
REDUCED = frozenset({MARKDOWN, MERGE})
MAX_STEPS = 20
"""Commits of the head's own line walked back to the reviewed head; a longer line is ``full``."""
COMPARE_FILES_CAP = 300
"""GitHub cuts a compare file list at 300 entries without saying so: a list that long is unreadable."""
_SHA = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")
AHEAD, SAME_COMMIT, OTHER, UNREADABLE = "ahead", "same", "other", "unreadable"
"""Relations of a compare: ``other`` is a readable answer (behind, diverged, or a commit that does not exist);
``unreadable`` is a failed read, which no caller may take for ``other``."""


class Reader(Protocol):
    """The commit facts ``classify`` needs."""

    def parents(self, sha: str) -> tuple[str, ...] | None:
        """The parents of ``sha``; None when unreadable."""

    def compare(self, earlier: str, later: str) -> tuple[str, list[str] | None]:
        """``ahead`` (``later`` contains ``earlier``), ``same`` or ``other``, and the paths of ``earlier...later``
        (from their merge base to ``later``); the paths are None when unreadable or possibly cut."""


def _markdown(paths: list[str]) -> bool:
    return all(is_markdown_path(path) for path in paths)


def classify(reader: Reader, *, reviewed: str, head: str, base: str, records: bool = False) -> str:
    """The class of ``head`` against the reviewed head ``reviewed``; ``base`` is the base commit the pull request is
    judged against (a merged parent must be in it). While the review records decide (``records``) the head's line
    alone names the class: a merge of the base stays ``merge`` when all it changed since the reviewed head is
    Markdown, or nothing (ADR-3099)."""
    if reviewed == head:
        return SAME
    relation, changed = reader.compare(reviewed, head)
    if relation == SAME_COMMIT:
        return SAME
    if relation != AHEAD:
        return FULL
    if not records and changed is not None and _markdown(changed):
        return MARKDOWN
    # The list since the reviewed head also holds everything a merge brought from the base and may be cut; each step
    # below reads only the head's own line, bounded by the pull request's own files.
    current, merged = head, False
    for _ in range(MAX_STEPS):
        if current == reviewed:
            return MERGE if merged else MARKDOWN
        parents = reader.parents(current)
        if parents is None or len(parents) not in (1, 2):
            return FULL
        if len(parents) == 1:
            relation, own = reader.compare(parents[0], current)
            if relation != AHEAD or own is None or not _markdown(own):
                return FULL
        elif not _clean_merge(reader, current, parents[0], parents[1], base):
            return FULL
        merged = merged or len(parents) == 2
        current = parents[0]
    return FULL


def _clean_merge(reader: Reader, merge: str, first: str, second: str, base: str) -> bool:
    """Whether ``merge`` takes the base commit ``second`` into the branch ``first`` without a change of its own."""
    relation, _paths = reader.compare(second, base)
    if relation not in (AHEAD, SAME_COMMIT):
        return False
    relation, result = reader.compare(second, merge)
    _branch_relation, branch = reader.compare(second, first)
    if relation != AHEAD or result is None or branch is None:
        return False
    return set(result) <= set(branch)


class GitHubReader:
    """``Reader`` over the GitHub REST API the guard uses (``api.request``); a rate limit is raised, as in the
    guard, every other failure is unreadable."""

    def __init__(self, api: Any, repo: str) -> None:
        self.api = api
        self.repo = repo

    def _read(self, path: str) -> tuple[int | None, Any]:
        """The status and the answer; the status is None when the request failed."""
        try:
            status, data, _headers = self.api.request("GET", f"/repos/{self.repo}/{path}")
        except Exception as exc:
            if is_rate_limit_error(exc):
                raise
            return None, None
        return status, data

    def _get(self, path: str) -> Any:
        status, data = self._read(path)
        return data if status == 200 and isinstance(data, dict) else None

    def parents(self, sha: str) -> tuple[str, ...] | None:
        if _SHA.fullmatch(sha) is None:
            return None
        data = self._get(f"commits/{sha}")
        found = data.get("parents") if data is not None else None
        if not isinstance(found, list):
            return None
        shas = tuple(entry.get("sha") for entry in found if isinstance(entry, dict))
        if len(shas) != len(found) or not all(isinstance(s, str) and _SHA.fullmatch(s) for s in shas):
            return None
        return shas

    def compare(self, earlier: str, later: str) -> tuple[str, list[str] | None]:
        if _SHA.fullmatch(earlier) is None or _SHA.fullmatch(later) is None:
            return OTHER, None
        if earlier == later:
            return SAME_COMMIT, []
        code, data = self._read(f"compare/{earlier}...{later}")
        if code == 404:
            return OTHER, None
        if code != 200 or not isinstance(data, dict):
            return UNREADABLE, None
        relation = {"identical": SAME_COMMIT, "ahead": AHEAD, "behind": OTHER, "diverged": OTHER}.get(
            str(data.get("status")), UNREADABLE
        )
        if relation == AHEAD and data.get("behind_by") != 0:
            relation = UNREADABLE
        files = data.get("files")
        if not isinstance(files, list) or len(files) >= COMPARE_FILES_CAP:
            return relation, None
        return relation, github_file_paths(files)


WHOLE = "--ignore-submodules=none"
"""Every diff names it: `ignore` in `.gitmodules`, a file of the pull request, hides a moved submodule from git."""


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True, check=False)


class GitReader:
    """``Reader`` over a local clone (``git``); a failed command is unreadable."""

    def __init__(self, repo: Path) -> None:
        self.repo = repo

    def parents(self, sha: str) -> tuple[str, ...] | None:
        done = _git(self.repo, "rev-list", "--parents", "-n", "1", sha)
        if done.returncode != 0 or not done.stdout.split():
            return None
        return tuple(done.stdout.split()[1:])

    def compare(self, earlier: str, later: str) -> tuple[str, list[str] | None]:
        if _git(self.repo, "rev-parse", "--verify", "-q", f"{earlier}^{{commit}}").returncode != 0:
            return OTHER, None
        if (
            _git(self.repo, "rev-parse", f"{earlier}^{{commit}}").stdout
            == _git(self.repo, "rev-parse", f"{later}^{{commit}}").stdout
        ):
            return SAME_COMMIT, []
        ancestor = _git(self.repo, "merge-base", "--is-ancestor", earlier, later).returncode == 0
        names = ("diff", WHOLE, "--name-only", "-z", "--no-renames")
        done = _git(self.repo, "-c", "core.quotePath=false", *names, f"{earlier}...{later}")
        if done.returncode != 0:
            return UNREADABLE, None
        return (AHEAD if ancestor else OTHER), [path for path in done.stdout.split("\0") if path]


# --- the reviewer's start text -------------------------------------------------------------------------------------


@dataclass
class Scope:
    """What the reduced review of a head reads: its class, the merges of the base on its line and the files to read."""

    head_class: str
    reviewed: str
    head: str
    merges: list[dict[str, str]] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    dependencies: list[str] = field(default_factory=list)
    texts: list[dict[str, str]] = field(default_factory=list)
    """The Markdown-only commits on a ``merge`` head's line (``commit``, ``parent``), whose text the pass reads too."""
    text_files: list[str] = field(default_factory=list)
    brought: list[dict[str, str]] = field(default_factory=list)
    """What each merge brought from the base into ``files`` and ``dependencies`` (``merge``, ``path``, ``added``,
    ``removed``): named with its size, not repeated, because the base's own pull requests reviewed it."""
    resolutions: dict[str, str] | None = field(default_factory=dict)
    """The own content of each merge (``git show --remerge-diff``): the merge against git's automatic merge of its
    parents, empty for a merge without a resolution; None when git cannot show it or the size of what a merge brought,
    and the diff falls back to all that the merges changed in the files."""
    base: str | None = None
    """The base commit the head is classed against (``--base-sha``)."""
    reviewed_base: str | None = None
    """The base commit named when the reviewed head came, still in the base (``_same_base``)."""
    base_tip: str | None = None
    """The newest commit of the base proved since the reviewed head came, still in the base (``_same_base``)."""


def _first_parent_line(repo: Path, reviewed: str, head: str) -> list[tuple[str, tuple[str, ...]]] | None:
    """``(commit, parents)`` of every commit on the head's own line after ``reviewed``, newest first; None when the
    walk does not reach ``reviewed`` (a commit cannot be read, or the line ends before it)."""
    found: list[tuple[str, tuple[str, ...]]] = []
    reader = GitReader(repo)
    current = head
    while current != reviewed:
        parents = reader.parents(current) or ()
        if not parents:
            return None
        found.append((current, parents))
        current = parents[0]
    return found


def python_imports(source: str, path: str) -> set[str]:
    """Module names a Python file imports, relative imports resolved against its package."""
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError):
        return set()
    package = posixpath.dirname(path).replace("/", ".")
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                parts = package.split(".") if package else []
                parts = parts[: len(parts) - (node.level - 1)] if node.level > 1 else parts
                base = ".".join([*parts, base] if base else parts)
            names.add(base)
            names.update(f"{base}.{alias.name}" if base else alias.name for alias in node.names)
    return {name for name in names if name}


_TS_IMPORT = re.compile(r"""(?:from\s+|import\s*\(\s*|import\s+)['"](\.{1,2}/[^'"]+)['"]""")
_TS_SUFFIXES = ("", ".ts", ".tsx", ".js", ".jsx", "/index.ts", "/index.tsx", "/index.js")


def script_imports(source: str, path: str) -> set[str]:
    """Repository paths a TypeScript or JavaScript file imports relatively (every form it may resolve to)."""
    found: set[str] = set()
    for target in _TS_IMPORT.findall(source):
        joined = posixpath.normpath(posixpath.join(posixpath.dirname(path), target))
        found.update(joined + suffix for suffix in _TS_SUFFIXES)
    return found


def _module_of(path: str) -> str:
    module = path[: -len(".py")].replace("/", ".")
    return module[: -len(".__init__")] if module.endswith(".__init__") else module


@dataclass(frozen=True)
class Imports:
    """What one file imports directly: Python module names and script paths."""

    modules: frozenset[str] = frozenset()
    scripts: frozenset[str] = frozenset()

    def reach(self, candidate: str) -> bool:
        """Whether ``candidate`` (a repository path) is one of these imports."""
        if candidate.endswith(".py"):
            module = _module_of(candidate)
            return any(module == name or module.endswith("." + name) for name in self.modules)
        return candidate in self.scripts


def imports_of(path: str, source: str) -> Imports:
    """The direct imports of the file ``path`` with ``source``; none for a file of another language."""
    if path.endswith(".py"):
        return Imports(modules=frozenset(python_imports(source, path)))
    if path.endswith((".ts", ".tsx", ".js", ".jsx")):
        return Imports(scripts=frozenset(script_imports(source, path)))
    return Imports()


def _holds(repo: Path, later: str, earlier: str) -> bool | None:
    """Whether the commit ``later`` contains ``earlier``; None when git cannot tell."""
    return {0: True, 1: False}.get(_git(repo, "merge-base", "--is-ancestor", earlier, later).returncode)


def _same_base(
    repo: Path, *, reviewed: str, head: str, base: str, reviewed_base: str | None, base_tip: str | None
) -> bool:
    """Whether the base still holds every commit of it the earlier review of ``reviewed`` left out of its diff
    (ADR-3099): then the diff holds nothing of the base today that this review was not shown. A pull request moved to
    another base, or a base rewritten under its own name, has lost such a commit.

    ``reviewed_base`` is the merge base of ``head`` the hub's job names, or without a job the base commit the earlier
    review names, and ``base_tip`` the newest commit of the base that is proved since; every state the base had in
    between lies in it. The caller names both, never from today's
    base, which would prove itself. The clone proves the rest: ``base`` is the tip of a branch of its remote and does
    not hold ``head`` (so it is neither ``base_tip`` repeated nor the pull request's own branch), it holds ``base_tip``,
    and ``base_tip`` holds ``reviewed_base``. A base that only moved on holds them still; a rewritten one does not.
    A value that is missing or no full commit ID, several merge bases and a failed read prove nothing."""
    if reviewed_base is None or base_tip is None:
        return False
    if any(_SHA.fullmatch(sha) is None for sha in (reviewed, head, base, reviewed_base, base_tip)):
        return False
    tips = _git(repo, "for-each-ref", "--points-at", base, "--format=%(refname)", "refs/remotes")
    if tips.returncode != 0 or not tips.stdout.split() or _holds(repo, base, head) is not False:
        return False
    if not (_holds(repo, base, base_tip) and _holds(repo, base_tip, reviewed_base)):
        return False
    found = _git(repo, "merge-base", "--all", reviewed, base)
    return found.returncode == 0 and len(found.stdout.split()) == 1


def scope_of(
    repo: Path,
    *,
    reviewed: str,
    head: str,
    base: str,
    records: bool = False,
    reviewed_base: str | None = None,
    base_tip: str | None = None,
) -> Scope:
    """The class of ``head`` and what its reduced review reads (local clone; ``records`` as in ``classify``). A line
    that cannot be walked down to ``reviewed``, or a list of files that cannot be read, makes the class ``full``: a
    reduced review never misses a merge without saying so. With ``records`` a merge is ``full`` as well unless
    ``reviewed_base`` and ``base_tip`` prove the same base (``_same_base``)."""
    head_class = classify(GitReader(repo), reviewed=reviewed, head=head, base=base, records=records)
    if (
        records
        and head_class == MERGE
        and not _same_base(
            repo, reviewed=reviewed, head=head, base=base, reviewed_base=reviewed_base, base_tip=base_tip
        )
    ):
        return Scope(FULL, reviewed, head)
    scope = Scope(head_class, reviewed, head, base=base, reviewed_base=reviewed_base, base_tip=base_tip)
    if head_class == MARKDOWN:
        scope.files = GitReader(repo).compare(reviewed, head)[1] or []
    if head_class != MERGE:
        return scope
    line = _first_parent_line(repo, reviewed, head)
    pairs = [(base, head)]
    for commit, parents in line or []:
        pairs += [(parents[0], commit), *([(parents[1], parents[0])] if len(parents) == 2 else [])]
    read = {pair: GitReader(repo).compare(*pair)[1] for pair in pairs}
    changed = {pair: set(paths) for pair, paths in read.items() if paths is not None}
    if line is None or len(changed) != len(read):
        return Scope(FULL, reviewed, head)
    # The pull request's files: those it changes at the head, and those the branch had changed before each merge,
    # so a file a merge set back to the base's version is read as well.
    touched = set(changed[base, head])
    for _commit, parents in line:
        if len(parents) == 2:
            touched |= changed[parents[1], parents[0]]
    imports: list[Imports] = []
    for path in sorted(touched):
        source = _git(repo, "show", f"{head}:{path}")
        if source.returncode == 0:
            imports.append(imports_of(path, source.stdout))
    files: set[str] = set()
    dependencies: set[str] = set()
    text_files: set[str] = set()
    for commit, parents in line:
        if len(parents) != 2:
            scope.texts.append({"commit": commit, "parent": parents[0]})
            text_files |= changed[parents[0], commit]
            continue
        scope.merges.append({"merge": commit, "branch": parents[0], "base": parents[1]})
        brought = changed[parents[0], commit]
        files.update(brought & touched)
        dependencies.update(c for c in brought - touched if any(found.reach(c) for found in imports))
    scope.files = sorted(files)
    scope.dependencies = sorted(dependencies)
    scope.text_files = sorted(text_files)
    paths = [*scope.files, *scope.dependencies]
    for merge in scope.merges:
        brought = _numstat(repo, merge["branch"], merge["merge"], paths)
        resolution = _resolution(repo, merge["merge"])
        if brought is None or resolution is None or scope.resolutions is None:
            # one unreadable fact of one merge: the start text carries the complete diff instead (fail complete)
            scope.resolutions = None
        else:
            scope.brought += brought
            scope.resolutions[merge["merge"]] = resolution
    return scope


def _numstat(repo: Path, branch: str, merge: str, paths: list[str]) -> list[dict[str, str]] | None:
    """Added and removed lines per path from ``branch`` to ``merge`` (``-`` for a binary file); none without paths,
    None when git fails."""
    if not paths:
        return []
    sizes = ("diff", WHOLE, "--numstat", "-z", "--no-renames")
    done = _git(repo, "-c", "core.quotePath=false", *sizes, branch, merge, "--", *paths)
    if done.returncode != 0:
        return None
    found: list[dict[str, str]] = []
    for entry in done.stdout.split("\0"):
        parts = entry.split("\t", 2)
        if len(parts) == 3 and parts[2]:
            found.append({"merge": merge, "path": parts[2], "added": parts[0], "removed": parts[1]})
    return found


def _resolution(repo: Path, merge: str) -> str | None:
    """What ``merge`` resolved itself: its difference from git's automatic merge of its parents; None when this git
    cannot show it (``--remerge-diff`` needs git 2.36)."""
    done = _git(repo, "-c", "core.quotePath=false", "show", WHOLE, "--remerge-diff", "--format=", merge)
    return done.stdout if done.returncode == 0 else None


QUALITY_PROMPT = (
    "Check this pull request against the pull request quality rules of A38 (docs/a38.md in DFXswiss/agent)."
)


CLASSES_REDUCED = (
    'Finding classes (REVIEW.md, "Three classes of finding"; switch finding_classes, ADR-2294): first read the'
    " task's to-do list with task.todo_list; what stands there as open is known and is not reported again.",
    "Check every to-do the changes above claim as done; one that is not done is a finding of the class task_todo"
    " that names that to-do.",
    "Give every finding one class: merge_blocker only with one harm of build, regression, security, data, money,"
    " rule or false_rule; task_todo for what the task still needs, a missing test among it; hint for neither.",
    "Where you cannot decide between merge_blocker and task_todo, the harms security, data and money make it a merge"
    " blocker and every other case a to-do.",
    "A defect from before this pull request that it neither touches nor worsens is reported once, as a task of its"
    " own, and is no finding.",
    "Here a defect is a merge blocker: to-dos and hints never hold the comment.",
    "Record the result as the review record of this run, with the class of every finding and the harm of every merge"
    " blocker.",
)
"""The finding classes in the start text of a reduced review while the switch ``finding_classes`` is on (the same
rules as ``CLASSES_PROMPT`` of ``agent_hub.coordinator.texts``, for the scope of the reduced review; ADR-2294)."""
RESULT_COMMENT = "Answer with the result as the A38 Review 1 comment of this head."
"""How the reviewer of a reduced review gives its result while the review comments decide."""
RECORDS_FULL = (
    "While the review records decide, a record counts only for exactly its head and its run: this review reads the"
    " complete diff, whatever an earlier head's record says."
)
RESULT_RECORD = (
    "Give the result as the Review {run} record of this head with review.verdict: passed only without a merge blocker,"
    " rejected with every merge blocker you found; post no review comment, the hub refuses one while the review records"
    " decide."
)
"""The result of a review while the review records decide (``records``, the session rules of ``records_decide``): the
ordinary record of its run at the head."""


def reviewed_class(scope: Scope, *, records: bool = False) -> str:
    """The class the session acts on: the head's own. While the review records decide, ``merge`` only where the head's
    line holds nothing but merges of the base, at least one, and git showed what each of them resolved (ADR-3099);
    every other reduced class is ``full`` then: a commit of its own, also of Markdown, or a resolution that cannot be
    read counts as changed."""
    if not records or scope.head_class not in REDUCED:
        return scope.head_class
    merges, shown = {merge["merge"] for merge in scope.merges}, scope.resolutions or {}
    resolved = scope.head_class == MERGE and not scope.texts and bool(merges) and merges == shown.keys()
    return MERGE if resolved else FULL


def start_text(
    scope: Scope, *, compliance: str, number: int | None, classes: bool = False, records: bool = False, run: int = 1
) -> str:
    """The reviewer's start text of a reduced review (one pass); for ``full`` and ``same`` the full review's. With
    ``classes`` a reduced review's text ends with the finding classes (``CLASSES_REDUCED``), its scope unchanged. With
    ``records`` (the hub's switch ``records_decide``) the text asks for the record of review run ``run``
    (``RESULT_RECORD``), and a reduced review reads the conflict resolutions only (``_resolved``)."""
    pull = f"pull request #{number}" if number is not None else "this pull request"
    lines = [compliance, QUALITY_PROMPT]
    if reviewed_class(scope, records=records) not in REDUCED:
        lines.append(f"Review the complete diff of {pull}.")
        if records:
            lines += [RECORDS_FULL, RESULT_RECORD.format(run=run)]
        return "\n".join(lines) + "\n"
    if records:
        text = _resolved(scope, lines, pull, run) + RESULT_RECORD.format(run=run) + "\n"
        named = "\n".join(CLASSES_REDUCED).replace("never hold the comment", "never hold the review")
    else:
        text = _reduced(scope, lines, pull) + RESULT_COMMENT + "\n"
        named = "\n".join(CLASSES_REDUCED)
    return text + named + "\n" if classes else text


_JOB_ONLY = (
    " Where the answer of github.get_pull_request has review2_model, also as null, only the platform job shows it: a"
    " Review 2 of another model may not count, and no verdict names its model."
)
"""The proof of an earlier Review 2 where the approval policy names its model (ADR-1882): the hub's job alone, which
names only a record that counts (``agent_hub.coordinator.store.reviewed_of``)."""


def _resolved(scope: Scope, lines: list[str], pull: str, run: int) -> str:
    """The start text of a reduced review while the review records decide (ADR-3099): what the merges of the base
    resolved themselves and the code that touches, the conditions the reviewer checks first, and when it reads the
    complete diff instead."""
    lines += [
        f"This is the reduced Review {run} of head {scope.head} of {pull} (docs/a38.md, Review records; ADR-3099).",
        f"The last head with a clean Review {run} record is {scope.reviewed}; since then the branch only took in the"
        " base branch, by the merges below.",
        "First check that this holds, with github.get_pull_request and github.list_reviews: the base of the pull"
        " request is no release base (staging, main or master), each merge below took in that base and nothing else,"
        " and no person's newest review requests changes.",
        "Check that the base is still the one the earlier review read its diff against: the platform job of this review"
        f" names that head with the base commit {scope.reviewed_base} and the proved base tip {scope.base_tip}, which"
        " the hub does only for an unchanged base that was not rewritten"
        + (
            f"; or the summary of that review names {scope.reviewed_base} as its base commit or the commit its diff"
            " started at"
            if scope.reviewed_base == scope.base_tip
            else ""
        )
        + f". The command found both in {scope.base}, which must be the newest commit of the pull request's base"
        " branch; a commit computed from today's base proves nothing. A pull request moved to another base, or a base"
        " rewritten since, holds code that review never read.",
        f"Then check the earlier reviews of both runs. The list of verdicts is not truncated, {scope.reviewed} has a"
        " passed verdict, and every rejected verdict on an earlier head is older than every passed verdict on"
        f" {scope.reviewed}. The list names no run, so the clean record of Review {run} is shown by one of two facts:"
        " the platform job of this review (get_task_messages of your task) names that head as the last head with a"
        f" clean Review {run} record; or passed verdicts of two sessions name it, neither a visual review, and"
        " get_operation with each verdict_id answers review_record accepted: a head takes one record of each run, so"
        " these are its Review 1 and its Review 2." + (_JOB_ONLY if run == 2 else ""),
        f"Where one of these does not hold or cannot be read, review the complete diff of {pull}.",
    ]
    lines += [f"Merge {m['merge']}: branch {m['branch']} with base {m['base']}." for m in scope.merges]
    lines += [
        "Read the resolution of each merge, git show --remerge-diff <merge> (the merge against git's automatic merge of"
        " its parents; the diff below holds them all, and none is there when no merge resolved anything itself), and"
        " the code each resolution touches: its callers, its tests and the rules the resolved lines stand under.",
        "Does the resolution keep what the pull request does and what the base does? Every merge blocker you find there"
        " holds the merge as in any review, whether the pull request, the base or the resolution brought it in.",
        "What the earlier review read and the merges did not touch, and what the base brought in its own pull requests,"
        " is not reviewed again; read git diff <branch> <merge> -- <file> of a file below where the resolution depends"
        " on it.",
    ]
    lines += [f"Base change in {b['path']} (merge {b['merge']}): +{b['added']} -{b['removed']}." for b in scope.brought]
    lines.append(
        "Where a resolution cannot be judged on its own - it rewrites the change, reaches into code the diff does not"
        f" show, or is a binary file -, review the complete diff of {pull} and say so in the summary of the verdict."
    )
    lines.append(
        "One complete pass of both lanes; confirm automerge_class only when the pull request's text declares an"
        " auto-merge class and it still holds for this head."
    )
    return "\n".join(lines) + "\n"


def _reduced(scope: Scope, lines: list[str], pull: str) -> str:
    """The start text of a reduced review without the finding classes and without the way of its result."""
    lines += [
        f"This is the reduced review of head {scope.head} of {pull} (A38, reduced review, ADR-1193).",
        f"Its last reviewed head is {scope.reviewed}: read the Review 1 and Review 2 comments of {pull} that name it;"
        " their verdict stands for everything this head did not change.",
    ]
    if scope.head_class == MARKDOWN:
        lines.append(
            "Since that head only Markdown changed. Review the changed text below against the rules for texts and"
            " against the code it describes; one pass."
        )
    else:
        lines += [
            "Since that head the branch only took in the base branch (merges below, no change of its own).",
            "Review what the merges changed in the files of the pull request and in the files they import directly:"
            " does the pull request still do what the earlier review accepted, with the base's new code?"
            " A behaviour the merge changed in these files is a finding; one pass.",
        ]
        for merge in scope.merges:
            lines.append(f"Merge {merge['merge']}: branch {merge['branch']} with base {merge['base']}.")
        lines.append("Files of the pull request the merges changed: " + (", ".join(scope.files) or "none") + ".")
        lines.append("Files they import that the merges changed: " + (", ".join(scope.dependencies) or "none") + ".")
        if scope.texts:
            lines.append(
                "Markdown its own commits changed on this line (review the text too): "
                + (", ".join(scope.text_files) or "none")
                + "."
            )
        if scope.resolutions is not None:
            lines.append(
                "The diff below holds only what each merge resolved itself (git show --remerge-diff <merge>: the"
                " merge against git's automatic merge of its parents; none for a merge without a resolution)"
                + (" and the text of the Markdown commits" if scope.texts else "")
                + ". What the base brought into the files above was reviewed in its own pull requests and is not"
                " repeated here; read a file of it with git diff <branch> <merge> -- <file> where the pull request's"
                " code or the resolution depends on it."
            )
            for item in scope.brought:
                lines.append(
                    f"Base change in {item['path']} (merge {item['merge']}): +{item['added']} -{item['removed']}."
                )
        else:
            lines.append("The diff below holds everything the merges changed in the files above.")
    return "\n".join(lines) + "\n"


def diff_of(repo: Path, scope: Scope) -> str:
    """The diff the reduced review reads: the changed text, or what each merge resolved itself (all it changed in
    the files above when git cannot show the resolution)."""
    if scope.head_class == MARKDOWN:
        return _git(repo, "diff", WHOLE, scope.reviewed, scope.head, "--", *scope.files).stdout
    if scope.head_class != MERGE:
        return ""
    if scope.resolutions is not None:
        merged = "".join(scope.resolutions.get(merge["merge"], "") for merge in scope.merges)
    else:
        paths = [*scope.files, *scope.dependencies]
        pairs = [(merge["branch"], merge["merge"]) for merge in scope.merges] if paths else []
        merged = "".join(_git(repo, "diff", WHOLE, *pair, "--", *paths).stdout for pair in pairs)
    texts = "".join(_git(repo, "diff", WHOLE, text["parent"], text["commit"]).stdout for text in scope.texts)
    return merged + texts


def _cmd_scope(args: argparse.Namespace) -> int:
    from .a38_review import COMPLIANCE_PROMPT  # noqa: PLC0415 - the guard's sentence, one source

    repo = Path(args.repo)
    scope = scope_of(
        repo,
        reviewed=args.reviewed,
        head=args.head,
        base=args.base_sha,
        records=args.records,
        reviewed_base=args.reviewed_base,
        base_tip=args.base_tip,
    )
    if args.prompt:
        text = start_text(
            scope,
            compliance=COMPLIANCE_PROMPT,
            number=args.pr,
            classes=args.classes,
            records=args.records,
            run=args.run,
        )
        diff = diff_of(repo, scope) if reviewed_class(scope, records=args.records) in REDUCED else ""
        Path(args.prompt).write_text(text + ("\n```diff\n" + diff + "```\n" if diff else ""), encoding="utf-8")
    json.dump(
        {
            "class": reviewed_class(scope, records=args.records),
            "reviewed": scope.reviewed,
            "head": scope.head,
            "merges": scope.merges,
            "files": scope.files,
            "dependencies": scope.dependencies,
        },
        sys.stdout,
        indent=2,
        sort_keys=True,
    )
    sys.stdout.write("\n")
    return 0


def add_scope_parser(sub: Any) -> None:
    scope_p = sub.add_parser(
        "review-scope",
        help="Classify a head against its last reviewed head and write the reduced review's start text",
    )
    scope_p.add_argument("--repo", required=True, help="Path to a clone that holds both heads and the base")
    scope_p.add_argument(
        "--reviewed",
        required=True,
        help="The last reviewed head (of the newest clear Review 2; with --records of the run's newest record, when it"
        " is clean)",
    )
    scope_p.add_argument("--head", required=True, help="The current head")
    scope_p.add_argument(
        "--base-sha",
        required=True,
        dest="base_sha",
        help="The pull request's base commit; with --records the full SHA of the newest commit of the base branch in"
        " the clone, the tip of a branch of its remote",
    )
    scope_p.add_argument(
        "--reviewed-base",
        dest="reviewed_base",
        help="With --records: the full SHA of the base commit the hub's job names, or else the one the earlier review"
        " names as the one it read its diff against, never one computed now; without it, or when --base-tip does not"
        " contain it, the class is full",
    )
    scope_p.add_argument(
        "--base-tip",
        dest="base_tip",
        help="With --records: the full SHA of the newest commit of the base the hub's job names as proved, or without a"
        " job the commit of --reviewed-base again; without it, or when --base-sha does not contain it, the class is"
        " full",
    )
    scope_p.add_argument("--pr", type=int, help="The pull request number named in the start text")
    scope_p.add_argument("--prompt", help="Write the reviewer's start text with its diff to this file")
    scope_p.add_argument(
        "--classes",
        action="store_true",
        help="Add the finding classes to the start text of a reduced review (switch finding_classes, ADR-2294)",
    )
    scope_p.add_argument(
        "--records",
        action="store_true",
        help="The review records decide (switch records_decide): only a head whose line holds nothing but merges of the"
        " base keeps the class merge, for a review of their conflict resolutions; every other later head gets class"
        " full; the result is the record of --run",
    )
    scope_p.add_argument(
        "--run",
        type=int,
        choices=(1, 2),
        default=1,
        help="With --records, the review run (1 or 2) the start text is for",
    )
    scope_p.set_defaults(func=_cmd_scope)
