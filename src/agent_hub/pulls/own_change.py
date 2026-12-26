"""Whether the own change of a pull request is the same at two of its heads (ADR-2930): the comparison behind the
carry-over of a review to a head that only takes the base branch in.

The own change of a head is its diff against its merge base with the base branch. This module compares two of them file
by file and reads nothing itself: the hub hands it GitHub's comparisons (`agent_hub.pulls.review_carry`), a check by
hand hands it the diffs of a clone (`scripts/review_carry_proof.py`), so both give the same answer. It imports only the
standard library, so the script runs without an installed hub.

- **Any file**: the same status, the same earlier name and the same patch - every hunk with its context, without its
  line numbers, whitespace included (`same_patch`). A patch that moved is the same, a patch whose text or context
  changed is not.
- **A file without a patch** (binary, a mode change, too large): the same content at both heads and at both merge bases
  (`same_contents`).
- **A Markdown file**: the same added and removed lines in the same order, each block of them beside at least one of
  the same neighbours (`same_lines`), so where both sides added an entry at one place it counts as the same once both
  stand there, and an entry moved to another place does not.
- **A list of test runs or response times** (a CSV file, named by the caller): judged row by row over the four contents
  (`rows_kept`). A row the pull request did not change is the base's; one only the pull request changed is its own; of
  one both changed the newer run stands there.
- Everything else, a conflict resolution in a code file included, is another change.
"""

from __future__ import annotations

import csv
import io
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime

HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@")
TIME_COLUMNS = ("last_run", "measured_at")
"""The column of a list that names the time of a row's run or measurement."""
NEVER = datetime.min.replace(tzinfo=UTC)

Row = tuple[str, ...]


@dataclass(frozen=True)
class File:
    """One changed file of an own change, as a comparison names it; `patch` None when it names none."""

    name: str
    status: str
    previous: str | None = None
    patch: str | None = None


@dataclass(frozen=True)
class Block:
    """Added and removed lines that stand together, with the nearest unchanged line that is not blank on either side
    (None at the edge of the hunk)."""

    lines: tuple[str, ...]
    above: str | None
    below: str | None = None


@dataclass(frozen=True)
class Difference:
    """What two own changes leave open (`difference`): the files whose patches differ, those among them that only lack
    a patch, and the Markdown files that are the same by their lines."""

    changed: tuple[str, ...]
    unpatched: frozenset[str]
    kept: tuple[str, ...]


def hunks(patch: str) -> tuple[str, ...]:
    """The lines of a patch, each hunk's header without its line numbers and heading."""
    return tuple("@@" if HUNK.match(line) else line for line in patch.split("\n"))


def blocks(patch: str) -> list[Block]:
    """The blocks of a patch in their order."""
    found: list[Block] = []
    above: str | None = None
    own: list[str] = []
    waiting = False  # the last block has no line below it yet
    for line in [*patch.split("\n"), "@@ -0 +0 @@"]:  # a last header closes the last block
        if line[:1] in ("+", "-"):
            own.append(line)
            continue
        if line.startswith("\\"):  # "No newline at end of file"
            continue
        if own:
            found.append(Block(tuple(own), above))
            own, waiting = [], True
        if HUNK.match(line):
            above, waiting = None, False
        elif line.strip():
            if waiting:
                found[-1], waiting = replace(found[-1], below=line), False
            above = line
    return found


def _alike(before: File, after: File) -> bool:
    return (before.status, before.previous) == (after.status, after.previous)


def same_patch(before: File, after: File) -> bool:
    """The same change with the same context (module docstring, "Any file"); False without both patches."""
    if not _alike(before, after) or before.patch is None or after.patch is None:
        return False
    return hunks(before.patch) == hunks(after.patch)


def same_lines(before: File, after: File) -> bool:
    """The same blocks in the same order and place (module docstring, "A Markdown file")."""
    if not before.name.lower().endswith(".md") or not _alike(before, after):
        return False
    if before.patch is None or after.patch is None:
        return False
    old, new = blocks(before.patch), blocks(after.patch)
    return len(old) == len(new) and all(
        one.lines == other.lines and (one.above == other.above or one.below == other.below)
        for one, other in zip(old, new, strict=True)
    )


def difference(before: Sequence[File], after: Sequence[File]) -> Difference:
    """What the patches of two own changes leave open; nothing in `changed` means the same own change."""
    first = {file.name: file for file in before}
    second = {file.name: file for file in after}
    changed: list[str] = []
    unpatched: set[str] = set()
    kept: list[str] = []
    for name in sorted(first.keys() | second.keys()):
        old, new = first.get(name), second.get(name)
        if old is None or new is None:
            changed.append(name)
        elif same_patch(old, new):
            continue
        elif same_lines(old, new):
            kept.append(name)
        else:
            changed.append(name)
            if _alike(old, new) and (old.patch is None or new.patch is None):
                unpatched.add(name)
    return Difference(tuple(changed), frozenset(unpatched), tuple(kept))


def same_contents(old_base: str | None, reviewed: str | None, new_base: str | None, head: str | None) -> bool:
    """Whether a file without a patch is the same at both heads and at both merge bases, by its blob IDs (None where
    the file is absent)."""
    return reviewed == head and old_base == new_base


def _rows(text: str) -> dict[str, Row] | None:
    """The rows of a list by their first column, the header among them; None for a list that does not read or names a
    row twice."""
    found: dict[str, Row] = {}
    try:
        for row in csv.reader(io.StringIO(text, newline=""), strict=True):
            if not row:
                continue
            if row[0] in found:
                return None
            found[row[0]] = tuple(row)
    except csv.Error:
        return None
    return found


def _time(row: Row, column: int) -> datetime | None:
    """The time of a row, `NEVER` for a run that never was, None for one that does not read."""
    text = row[column] if column < len(row) else ""
    if text in ("", "0"):
        return NEVER
    try:
        found = datetime.fromisoformat(text)
        return None if found.tzinfo is None else found.astimezone(UTC)
    except (ValueError, OverflowError):
        return None


def _allowed(old: Row | None, own: Row | None, new: Row | None, column: int) -> tuple[Row | None, ...]:
    """The rows that may stand at the new head for one name (None: no row): `old` the row of the old merge base, `own`
    of the reviewed head, `new` of the new merge base."""
    if own == old:
        return (new,)
    if new in (old, own):
        return (own,)
    if own is None or new is None:
        return ()  # one side removed the row the other one changed
    mine, theirs = _time(own, column), _time(new, column)
    if mine is None or theirs is None:
        return ()
    newest = max(mine, theirs)
    return tuple(row for row, at in ((own, mine), (new, theirs)) if at == newest)


def rows_kept(old_base: str, reviewed: str, new_base: str, head: str) -> bool:
    """Whether a list at the new head holds both sides (module docstring, "A list of test runs or response times"),
    from its four contents. False for a list that does not read, names a row twice, has no time column or whose header
    changed."""
    old, own, new, now = _rows(old_base), _rows(reviewed), _rows(new_base), _rows(head)
    if not old or not own or not new or not now:
        return False
    header = next(iter(old.values()))
    if any(next(iter(rows.values())) != header for rows in (own, new, now)):
        return False
    column = next((header.index(name) for name in TIME_COLUMNS if name in header), None)
    if column is None:
        return False
    return all(
        now.get(name) in _allowed(old.get(name), own.get(name), new.get(name), column)
        for name in old.keys() | own.keys() | new.keys() | now.keys()
    )


def lists_of(repo: str, paths: Mapping[str, Mapping[str, str]], default: Mapping[str, str]) -> frozenset[str]:
    """The paths of a repository's lists: its own ones of `paths` by the lower-case name, else the `default` ones."""
    return frozenset(paths.get(repo.lower(), default).values())
