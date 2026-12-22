"""The refusal of `github.merge` for a pull request whose migrations do not fit its base (ADR-855; HOT-54, ADR-386,
ADR-504 sections 6 and 7).

`github.merge` reads the pull request's new and changed migrations (`migration_numbers.Reader.inputs`) and assesses
them against the file names of each series directory on the current tip of the base (`migration_numbers.assess`,
exactly as the status `agent/migrations` does). When a finding blocks, the merge is refused with one message
(`merge_refusal`): a first sentence, every finding with its own fix - in a numbered series the branch's new
migrations renumbered from the free number in their own order once one is `taken`, `duplicate` or `gap`
(`_renumbered`), in a series that takes IDs the ID to take -, the closing sentence of a branch or of a repair, and the
way to make the change (`MERGE_STEPS`), cut to `MESSAGE_MAX` printable ASCII characters.

This text was the merge note of the branch keeper (`github.keeper_migrations`), which left the runner with ADR-1316
work package P9a: the keeper renamed migrations in its own merge commits, `github.merge` only ever named them. A
byte-keeping rename of a repair the review decides (`REPAIR_TEXT`) does not block here, while the status stays red for
it. The module reads nothing: the merge passes what it read.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace

from agent_runner.github.migration_numbers import (
    FILE_RE,
    NEW_STATUSES,
    REPAIR_TEXT,
    Assessment,
    Finding,
    Inputs,
    Series,
)
from agent_runner.store.migration_files import version_text

RENUMBERABLE = frozenset({"taken", "duplicate", "gap"})
NAMED_MAX = 20
HEADING = "Migration numbers:"
MERGE_STEPS = (
    "Bring the base in with github.merge_base, make these changes there, commit with merge: true, push, and merge the"
    " new head."
)
MESSAGE_MAX = 1024
"""The longest error message of an operation answer (`operations.extensions.message_text`: printable ASCII)."""


def _order(name: str) -> tuple[int, str]:
    """Version, then name, of a well-named migration (`FILE_RE`: four digits first)."""
    return (int(name[:4]), name)


def _renumbered(entry: Series, fresh: Iterable[str], assessment: Assessment) -> list[tuple[str, str]]:
    """The renames of the branch's new migrations `fresh` of a numbered series: all of them from the free number in
    their order, once one is `taken`, `duplicate` or `gap` (module docstring)."""
    new = sorted((name for name in fresh if FILE_RE.fullmatch(name)), key=_order)
    due = {item.file for item in assessment.findings if item.series == entry.name and item.code in RENUMBERABLE}
    if not due & set(new):
        return []
    free = assessment.free[entry.name]
    renames: list[tuple[str, str]] = []
    for index, name in enumerate(new):
        target = f"{free + index:04d}{name[4:]}"
        if target != name:
            renames.append((f"{entry.dir}/{name}", f"{entry.dir}/{target}"))
    return renames


def _named(items: list[str]) -> str:
    more = f" and {len(items) - NAMED_MAX} more" if len(items) > NAMED_MAX else ""
    return ", ".join(items[:NAMED_MAX]) + more


def _reason(item: Finding, base_ref: str, ids: bool) -> str:
    if item.code == "changed" and item.repair:
        return item.repair
    if item.code == "changed":
        return f"it is on {base_ref} already and must not change - undo the change and add a new migration instead"
    if item.code == "requires":
        return (
            "a -- requires: line names a migration that is not in this series or not older - fix the line, or give this"
            " migration a new ID with scripts/new_migration.py --restamp"
        )
    if ids and item.code == "name" and FILE_RE.fullmatch(item.file) is None:
        return (
            "the name is not <id>_<name>.sql: name a new migration of this series with scripts/new_migration.py, or"
            " <UTC timestamp>_<name>.sql"
        )
    if ids:
        return {
            "name": "the name is not <id>_<name>.sql: a new migration of this series takes an ID"
            " (scripts/new_migration.py --convert)",
            "duplicate": f"its ID is not unique ({base_ref}, this branch or an open pull request with a lower number"
            " has it)",
        }[item.code]
    return {
        "taken": f"{item.file[:4]} is taken on {base_ref}",
        "duplicate": f"{item.file[:4]} is used twice in this branch",
        "gap": f"{item.file[:4]} leaves a gap after the last number on {base_ref}",
        "name": "the name is not NNNN_<name>.sql",
    }[item.code]


def _key(path: str, series_of: Mapping[str, str]) -> tuple[str, str]:
    """`(series, file name)` of a path, as a finding names its file."""
    directory, _, name = path.rpartition("/")
    return (series_of.get(directory, ""), name)


def _finding(item: Finding, base_ref: str, targets: Mapping[tuple[str, str], str], ids: bool) -> str:
    target = targets.get((item.series, item.file))
    reason = _reason(item, base_ref, ids)
    if target is not None:
        return f"{item.series} {item.file}: {reason}; rename it to {target}"
    if item.free is not None:
        kind = "ID" if ids else "number"
        return f"{item.series} {item.file}: {reason}; give it the {kind} {version_text(item.free)}"
    return f"{item.series} {item.file}: {reason}"


def _closing(assessment: Assessment, base_ref: str) -> str:
    """The closing sentence of a refusal that names a finding to fix; on a repair branch the one of ADR-504 section
    7."""
    if assessment.repairs:
        return (
            f"This branch repairs a duplicate on {base_ref}: move only unreleased migrations of the series from the"
            " duplicate on, keep the dependency order, and rewrite the references to them, also in lines on"
            f" {base_ref}."
        )
    return (
        "Rename only this branch's own new migrations and the references to them in this branch's own files; never"
        f" change a migration or a reference to a migration or an ADR that is on {base_ref}."
    )


def note(assessment: Assessment, renames: list[tuple[str, str]], series_of: Mapping[str, str], base_ref: str) -> str:
    """Every finding of `assessment` with the number or ID to take (`renames`: the branch's new migrations of a
    numbered series in their order, `_renumbered`) and the closing sentence; "" when nothing is found."""
    findings = assessment.findings
    if not findings:
        return ""
    targets = {_key(old, series_of): new.rpartition("/")[2] for old, new in renames}
    parts = [HEADING, f"the new migrations of this branch do not fit {base_ref}:"]
    named = {(item.series, item.file) for item in findings}
    order = [f"{old} -> {new}" for old, new in renames if _key(old, series_of) not in named]
    if order:
        parts.append(f"to keep their order, rename also {_named(order)};")
    items = [_finding(item, base_ref, targets, item.series in assessment.ids) for item in findings]
    more = f"; and {len(items) - NAMED_MAX} more" if len(items) > NAMED_MAX else ""
    parts.append("; ".join(items[:NAMED_MAX]) + more + ".")
    parts.append(_closing(assessment, base_ref))
    return " ".join(parts)


def _ascii(text: str) -> str:
    """`text` with every character that is not printable ASCII replaced by `?`."""
    return "".join(char if " " <= char <= "~" else "?" for char in text)


def merge_refusal(found: Inputs, assessment: Assessment, base_ref: str) -> str | None:
    """The message `github.merge` refuses with (module docstring) when the pull request's migrations (`found`: what
    `migration_numbers.Reader.inputs` read, `assessment` its assessment against the current tip of `base_ref`) do not
    fit the base; None when nothing blocks.

    A rename of a repair whose `released.txt` cannot be trusted yet (`REPAIR_TEXT`: "the review decides which files
    are unreleased", ADR-504 section 7) does not block when it keeps the file's bytes (in an ID series: changes only
    its `-- requires:` lines) - which files are unreleased is the review's decision there. The status
    `agent/migrations` stays red for it; the merge, which a person or a session asks for after the review, does not
    refuse it. A rename that also changes the migration blocks."""
    moved = {
        (entry.name, change.previous.rpartition("/")[2])
        for entry in found.series
        for change in found.changes
        if change.status == "renamed"
        and change.previous is not None
        and change.previous.rpartition("/")[0] == entry.dir
        and (change.changes == 0 or (entry.ids and change.requirements_only))
    }
    blocking = tuple(
        item for item in assessment.findings if item.repair != REPAIR_TEXT or (item.series, item.file) not in moved
    )
    if not blocking:
        return None
    judged = replace(assessment, findings=blocking)
    renames: list[tuple[str, str]] = []
    for entry in found.series:
        if entry.ids or entry.name in judged.repairs:
            continue
        on_base = set(found.base.get(entry.name, ()))
        fresh = [
            name
            for change in found.changes
            if change.status in NEW_STATUSES
            for directory, _, name in [change.path.rpartition("/")]
            if directory == entry.dir and name not in on_base
        ]
        renames.extend(_renumbered(entry, fresh, judged))
    series_of = {entry.dir: entry.name for entry in found.series}
    first = f"This merge would break the migration series of {base_ref}. "
    last = f" {MERGE_STEPS}"
    text = note(judged, renames, series_of, base_ref)
    room = MESSAGE_MAX - len(first) - len(last)
    if len(text) > room:
        text = text[: room - 3] + "..."
    return _ascii(first + text + last)
