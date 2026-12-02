"""Migration numbers in the branch keeper (HOT-54, ADR-386 sections 1 and 3).

When the keeper (`github.keeper`) brings a moved base into a task branch, the base may have taken the number of a
migration the branch adds: two pull requests took the next free number of their branches, and the other one was merged
first. This module finds that and, where the keeper merges itself, renumbers the branch's own migration in the merge
commit - nobody gives numbers by hand.

- **Series** (`declared`): `.agent/migrations.json` of the base tree (`migration_numbers.parse_series`), read as one
  blob (`GET /git/blobs/{sha}`, never asked again for the same content); a base without it, or with one that does not
  fit, has no series and nothing is checked.
- **Check** (`check`): the branch's own changes - merge base to head (`own_changes`) - against the file names of each
  series directory of the base tip, with `migration_numbers.assess` exactly as the status `agent/migrations` does.
- **Renames** (`Plan.renames`): every `taken`, `duplicate` or `gap` finding of a new file of the branch becomes
  `<dir>/<free>_<name>.sql` with the number `assess` gives it. A file the base itself has is never moved. `changed`
  (a migration of the base was edited) and `name` (no `NNNN_<name>.sql`) are only named: they need the session.
- **Apply** (`apply`, only for a merge the keeper commits itself): the renames on the merged tree - the bytes stay, so
  the checksum does - and the old stems `NNNN_<name>` replaced by the new ones in the branch's own regular text files
  (every path whose merged entry differs from the base's; at most `TEXT_MAX` bytes, no NUL byte), as whole words. A
  file of the base, a migration or a reference that is on the base is never changed.
- **Note** (`note`): the paragraph the keeper adds to its notice and, after a renumbering, to its merge commit
  message: what was renamed and where references were updated, or - when the keeper did not merge - which number to
  take, and what only the session can fix.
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
    """`(old path, new path)` of the branch's own migrations to renumber."""

    @property
    def left(self) -> tuple[Finding, ...]:
        """The findings no rename fixes."""
        moved = {old.rpartition("/")[2] for old, _ in self.renames}
        return tuple(item for item in self.assessment.findings if item.file not in moved)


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


def listing(series: Iterable[Series], base: Mapping[str, tuple[str, str]]) -> dict[str, list[str]]:
    """The file names directly in each series directory of the base tree."""
    names: dict[str, list[str]] = {}
    for entry in series:
        prefix = f"{entry.dir}/"
        names[entry.name] = [
            path[len(prefix) :] for path in base if path.startswith(prefix) and "/" not in path[len(prefix) :]
        ]
    return names


def check(
    series: tuple[Series, ...],
    o: Mapping[str, tuple[str, str]],
    head: Mapping[str, tuple[str, str]],
    base: Mapping[str, tuple[str, str]],
) -> Plan:
    """The findings of the branch against the base tip and the renames that fix what they can (module docstring)."""
    assessment = assess(series, listing(series, base), own_changes(o, head))
    directory = {entry.name: entry.dir for entry in series}
    renames: list[tuple[str, str]] = []
    for item in assessment.findings:
        match = FILE_RE.fullmatch(item.file)
        old = f"{directory[item.series]}/{item.file}"
        if item.code not in RENUMBERABLE or item.free is None or match is None or old in base or old not in head:
            continue
        renames.append((old, f"{directory[item.series]}/{item.free:04d}_{match['name']}.sql"))
    return Plan(assessment, tuple(renames))


def _stem(path: str) -> str:
    return path.rpartition("/")[2].removesuffix(".sql")


def apply(
    plan: Plan, result: Files, base: Mapping[str, tuple[str, str]], store: merge_base.Store
) -> tuple[Files, list[str]]:
    """The merged tree with the renames and the updated references, and the paths whose text changed (module
    docstring). Every content of `result` the references are looked for in must be in `store`."""
    out = dict(result)
    done: list[tuple[str, str]] = []
    for old, new in plan.renames:
        if old in out and new not in out:
            out[new] = out.pop(old)
            done.append((old, new))
    if not done:
        return out, []
    stems = {_stem(old).encode(): _stem(new).encode() for old, new in done}
    words = re.compile(rb"(?<![A-Za-z0-9_])(" + b"|".join(re.escape(stem) for stem in stems) + rb")(?![A-Za-z0-9_])")
    edited: list[str] = []
    for path, (mode, sha) in sorted(out.items()):
        if base.get(path) == (mode, sha) or mode not in gitobj.REGULAR_MODES or sha not in store.known:
            continue
        if store.size(sha) > TEXT_MAX:
            continue
        data = store.read(sha)
        if b"\x00" in data:
            continue
        changed = words.sub(lambda found: stems[found.group(1)], data)
        if changed != data:
            out[path] = (mode, store.put(changed))
            edited.append(path)
    return out, edited


def _named(items: list[str]) -> str:
    more = f" and {len(items) - NAMED_MAX} more" if len(items) > NAMED_MAX else ""
    return ", ".join(items[:NAMED_MAX]) + more


def _finding(item: Finding, base_ref: str, renames: Mapping[str, str]) -> str:
    target = renames.get(item.file)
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


def note(plan: Plan, base_ref: str, *, merged: bool, edited: Iterable[str] = ()) -> str:
    """The paragraph of the notice (module docstring); "" when the branch's migrations fit the base."""
    if not plan.assessment.findings:
        return ""
    targets = {old.rpartition("/")[2]: new.rpartition("/")[2] for old, new in plan.renames}
    parts = [HEADING]
    if merged and plan.renames:
        renamed = [f"{old} -> {new}" for old, new in plan.renames]
        parts.append(
            f"{base_ref} took the numbers of new migrations of this branch, so the platform renamed them in the merge"
            f" commit: {_named(renamed)}."
        )
        changed = sorted(edited)
        if changed:
            parts.append(f"References to the old names were updated in the branch's own files: {_named(changed)}.")
        left = plan.left
    else:
        left = plan.assessment.findings
        parts.append(f"the new migrations of this branch do not fit {base_ref}:")
    if left:
        if merged and plan.renames:
            parts.append("Still to fix:")
        parts.append("; ".join(_finding(item, base_ref, {} if merged else targets) for item in left[:NAMED_MAX]) + ".")
        parts.append(
            "Rename only this branch's own new migrations and the references to them in this branch's own files; never"
            f" change a migration or a reference to a migration or an ADR that is on {base_ref}."
        )
    return " ".join(parts)
