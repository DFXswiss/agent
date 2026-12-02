"""Migration numbers in the branch keeper (HOT-54, ADR-386 sections 1 and 3).

When the keeper (`github.keeper`) brings a moved base into a task branch, the base may have taken the number of a
migration the branch adds: two pull requests took the next free number of their branches, and the other one was merged
first. This module finds that and, where the keeper merges itself, renumbers the branch's own migrations in the merge
commit - nobody gives numbers by hand.

- **Series** (`declared`): `.agent/migrations.json` of the base tree (`migration_numbers.parse_series`), read as one
  blob (`GET /git/blobs/{sha}`, never asked again for the same content); a base without it, or with one that does not
  fit, has no series and nothing is checked.
- **Check** (`check`): the branch's own changes - merge base to head (`own_changes`) - against the file names of each
  series directory of the base tip, with `migration_numbers.assess` exactly as the status `agent/migrations` does.
- **Renames** (`Plan.renames`): in a series where a new migration of the branch is `taken`, `duplicate` or `gap`, every
  new well-named migration of the branch in that series is renumbered from the base's free number in its own order
  (version, then name), so a migration that builds on another one still runs after it. A file the base has is never
  moved; `changed` (a migration of the base was edited) and `name` (no `NNNN_<name>.sql`) are only named - they need
  the session. Nothing is renamed (`Plan.held`) while an old or new name `NNNN_<name>` also names another migration in
  any series of the head or the base: a reference to it could not be told apart.
- **Apply** (`apply`, only for a merge the keeper commits itself): the renames on the merged tree, all at once; a
  renamed migration keeps its bytes, so its checksum stays. The old names are then replaced by the new ones, as whole
  words, in the branch's own regular text files - every path whose merged entry differs from the base's, except the
  renamed migrations themselves; at most `TEXT_MAX` bytes, no NUL byte. In a file the base has too, only the lines the
  base's version does not have are changed (a file whose base version is not at hand is left alone): a line of the
  base is never changed.
- **Note** (`note`): the paragraph the keeper adds to its notice and, after a renumbering, to its merge commit
  message: what was renamed and where references were updated, or - when the keeper did not rename - which number each
  migration takes, and what only the session can fix. `migration_numbers.describe` words the status of a pull request
  in at most 140 characters about its first finding; a notice names every finding and every rename, so it has its own
  wording.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from agent_runner.github import gitobj, merge_base
from agent_runner.github.client import GitHubClient
from agent_runner.github.migration_numbers import (
    FILE_RE,
    SERIES_PATH,
    Assessment,
    Change,
    Finding,
    Series,
    SeriesError,
    assess,
    parse_series,
)

Files = dict[str, tuple[str, str]]
RENUMBERABLE = frozenset({"taken", "duplicate", "gap"})
TEXT_MAX = 2 * 1024 * 1024
NAMED_MAX = 20
HEADING = "Migration numbers:"


@dataclass(frozen=True)
class Plan:
    assessment: Assessment
    renames: tuple[tuple[str, str], ...] = ()
    """`(old path, new path)` of the branch's own migrations to renumber, in order."""
    held: tuple[str, ...] = ()
    """Names `NNNN_<name>` that also name another migration: nothing is renamed then."""


async def declared(client: GitHubClient, repo: str, base: Mapping[str, tuple[str, str]]) -> tuple[Series, ...]:
    """The series the base tree declares (module docstring); () without a declaration or with one that does not fit."""
    entry = base.get(SERIES_PATH)
    if entry is None:
        return ()
    try:
        return parse_series(await merge_base.blob(client, repo, entry[1]))
    except SeriesError:
        return ()


def own_changes(o: Mapping[str, tuple[str, str]], head: Mapping[str, tuple[str, str]]) -> list[Change]:
    """The branch's changes from the merge base `o` to its head, as GitHub lists the files of a pull request."""
    found: list[Change] = []
    for path in sorted(set(o) | set(head)):
        if path not in o:
            found.append(Change(path, "added"))
        elif path not in head:
            found.append(Change(path, "removed"))
        elif o[path] != head[path]:
            found.append(Change(path, "modified"))
    return found


def _names(directory: str, files: Iterable[str]) -> list[str]:
    prefix = f"{directory}/"
    return [path[len(prefix) :] for path in files if path.startswith(prefix) and "/" not in path[len(prefix) :]]


def listing(series: Iterable[Series], base: Mapping[str, tuple[str, str]]) -> dict[str, list[str]]:
    """The file names directly in each series directory of the base tree."""
    return {entry.name: _names(entry.dir, base) for entry in series}


def _stem(path: str) -> str:
    return path.rpartition("/")[2].removesuffix(".sql")


def _order(name: str) -> tuple[int, str]:
    """Version, then name, of a well-named migration (`FILE_RE`: four digits first)."""
    return (int(name[:4]), name)


def check(
    series: tuple[Series, ...],
    o: Mapping[str, tuple[str, str]],
    head: Mapping[str, tuple[str, str]],
    base: Mapping[str, tuple[str, str]],
) -> Plan:
    """The findings of the branch against the base tip and the renames that fix what they can (module docstring)."""
    assessment = assess(series, listing(series, base), own_changes(o, head))
    renames: list[tuple[str, str]] = []
    for entry in series:
        own = [name for name in _names(entry.dir, head) if FILE_RE.fullmatch(name)]
        fresh = [name for name in own if f"{entry.dir}/{name}" not in o and f"{entry.dir}/{name}" not in base]
        new = sorted(fresh, key=_order)
        due = {item.file for item in assessment.findings if item.series == entry.name and item.code in RENUMBERABLE}
        if not due & set(new):
            continue
        free = assessment.free[entry.name]
        for index, name in enumerate(new):
            target = f"{free + index:04d}{name[4:]}"
            if target != name:
                renames.append((f"{entry.dir}/{name}", f"{entry.dir}/{target}"))
    moved = {old for old, _ in renames}
    others: set[str] = set()
    for entry in series:
        for name in _names(entry.dir, set(head) | set(base)):
            if name.endswith(".sql") and f"{entry.dir}/{name}" not in moved:
                others.add(_stem(name))
    held = sorted({_stem(path) for pair in renames for path in pair} & others)
    if held:
        return Plan(assessment, (), tuple(held))
    return Plan(assessment, tuple(renames))


def apply(
    plan: Plan, result: Files, base: Mapping[str, tuple[str, str]], store: merge_base.Store
) -> tuple[Files, list[str], list[tuple[str, str]]]:
    """The merged tree with the renames and the updated references, the paths whose text changed and the renames
    done (module docstring). The contents of `result` and of the base versions of the changed paths that should be
    looked at must be in `store`."""
    out = dict(result)
    moving = [(old, new) for old, new in plan.renames if old in out]
    staying = set(out) - {old for old, _ in moving}
    targets = [new for _, new in moving]
    if not moving or len(set(targets)) != len(targets) or staying & set(targets):
        return out, [], []
    entries = {old: out.pop(old) for old, _ in moving}
    for old, new in moving:
        out[new] = entries[old]
    stems = {_stem(old).encode(): _stem(new).encode() for old, new in moving}
    words = re.compile(rb"(?<![A-Za-z0-9_])(" + b"|".join(re.escape(stem) for stem in stems) + rb")(?![A-Za-z0-9_])")
    edited: list[str] = []
    renamed = set(targets)
    for path, (mode, sha) in sorted(out.items()):
        if path in renamed or base.get(path) == (mode, sha) or mode not in gitobj.REGULAR_MODES:
            continue
        if sha not in store.known or store.size(sha) > TEXT_MAX:
            continue
        data = store.read(sha)
        if b"\x00" in data:
            continue
        keep: set[bytes] = set()
        if path in base:
            if base[path][1] not in store.known:
                continue
            keep = set(store.read(base[path][1]).splitlines(keepends=True))
        lines = data.splitlines(keepends=True)
        changed = b"".join(
            line if line in keep else words.sub(lambda found: stems[found.group(1)], line) for line in lines
        )
        if changed != data:
            out[path] = (mode, store.put(changed))
            edited.append(path)
    return out, edited, moving


def base_versions(plan: Plan, result: Files, base: Mapping[str, tuple[str, str]]) -> set[str]:
    """The base's contents `apply` compares lines with: of every regular path the merge changed and the base has."""
    if not plan.renames:
        return set()
    return {
        base[path][1]
        for path, entry in result.items()
        if path in base and base[path] != entry and base[path][0] in gitobj.REGULAR_MODES
    }


def _named(items: list[str]) -> str:
    more = f" and {len(items) - NAMED_MAX} more" if len(items) > NAMED_MAX else ""
    return ", ".join(items[:NAMED_MAX]) + more


def _finding(item: Finding, base_ref: str, targets: Mapping[str, str]) -> str:
    target = targets.get(item.file)
    reason = {
        "taken": f"{item.file[:4]} is taken on {base_ref}",
        "duplicate": f"{item.file[:4]} is used twice in this branch",
        "gap": f"{item.file[:4]} leaves a gap after the last number on {base_ref}",
        "name": "the name is not NNNN_<name>.sql",
        "changed": f"it is on {base_ref} already and must not change - undo the change and add a new migration instead",
    }[item.code]
    if target is not None:
        return f"{item.series} {item.file}: {reason}; rename it to {target}"
    if item.free is not None:
        return f"{item.series} {item.file}: {reason}; give it the number {item.free:04d}"
    return f"{item.series} {item.file}: {reason}"


def note(
    plan: Plan,
    base_ref: str,
    *,
    merged: bool,
    edited: Iterable[str] = (),
    done: Iterable[tuple[str, str]] = (),
) -> str:
    """The paragraph of the notice (module docstring); "" when the branch's migrations fit the base. `merged` with the
    renames `done` says what the keeper renamed; otherwise each finding is named with the number to take."""
    findings = plan.assessment.findings
    if not findings:
        return ""
    renamed = list(done) if merged else []
    targets: dict[str, str] = (
        {} if renamed else {old.rpartition("/")[2]: new.rpartition("/")[2] for old, new in plan.renames}
    )
    parts = [HEADING]
    if renamed:
        pairs = [f"{old} -> {new}" for old, new in renamed]
        parts.append(
            f"{base_ref} took the numbers of new migrations of this branch, so the platform renumbered them in the"
            f" merge commit, in their order: {_named(pairs)}."
        )
        changed = sorted(edited)
        if changed:
            parts.append(f"References to the old names were updated in the branch's own files: {_named(changed)}.")
        moved = {old.rpartition("/")[2] for old, _ in renamed}
        left = [item for item in findings if item.file not in moved]
        if left:
            parts.append("Still to fix:")
    else:
        left = list(findings)
        parts.append(f"the new migrations of this branch do not fit {base_ref}:")
        named = {item.file for item in findings}
        order = [f"{old} -> {new}" for old, new in plan.renames if old.rpartition("/")[2] not in named]
        if order:
            parts.append(f"To keep their order, rename also {_named(order)};")
    if plan.held:
        parts.append(
            f"The platform renamed nothing because {_named(list(plan.held))} also names another migration, so a"
            " reference to it could not be told apart:"
        )
    if left:
        parts.append("; ".join(_finding(item, base_ref, targets) for item in left[:NAMED_MAX]) + ".")
        parts.append(
            "Rename only this branch's own new migrations and the references to them in this branch's own files; never"
            f" change a migration or a reference to a migration or an ADR that is on {base_ref}."
        )
    return " ".join(parts)
