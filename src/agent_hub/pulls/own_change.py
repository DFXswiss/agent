"""Whether the own change of a pull request is the same at two of its heads (ADR-2930): the comparison behind the
carry-over of a review to a head that only takes the base branch in.

The own change of a head is its diff against its merge base with the base branch. This module compares two of them file
by file and reads nothing itself: the hub hands it GitHub's comparisons (`agent_hub.pulls.review_carry`), a check by
hand hands it the diffs of a clone (`scripts/review_carry_proof.py`), so both give the same answer. It imports only the
standard library, so the script runs without an installed hub.

- **Any file**: the same status, the same earlier name and the same patch - every hunk with its context, without its
  line numbers, whitespace included (`same_patch`) - and either the same content at both heads and at both merge bases
  (`same_contents`) or, where the base branch changed the file as well, a place of every hunk nobody can mistake
  (`placed`): its lines of the base stand exactly once in the file at the old and at the new merge base, the base
  branch left the lines around them alone up to a line that stands only once in both texts, and every shortest line
  diff of the two texts, of at most `MAX_EDITS` lines, leaves them where they are. A merge that put the same lines
  beside another occurrence of their context has the same patch, so the patch alone does not say where they stand; and
  where the base branch changed the reviewed place, an equal one elsewhere may be another one, left over or new.
- **A file without a patch** (binary, a rename, a mode change, too large): the same content by its blob IDs
  (`same_contents`); at the merge bases under its earlier name. GitHub answers a renamed file whose content changed like
  one whose content did not, so a missing patch alone never says that nothing changed.
- **Every file**: the same mode at both heads and at both merge bases (`same_modes`), also of a list only one of the two
  changes names (`common`); no patch names a mode. What is no regular file, such as a symbolic link, is the same only by
  its content (`regular`): the text GitHub answers for a link is that of the file it names.
- **A list of test runs or response times** (`LISTS`, the same paths in every repository): judged row by row over the
  four contents (`rows_kept`). A row the pull request did not change is the base's; one only the pull request changed is
  its own; of one both changed the newer run stands there.
- **An entry of such a list** (`is_entry`, ADR-3245) that the reviewed change removed and the later one does not name:
  the base branch removed it as well. Only an entry no row needs any more is ever removed, so both did the same.
- Everything else, a conflict resolution in any other file included, is another change.
"""

from __future__ import annotations

import csv
import io
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import zip_longest

HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@")
TIME_COLUMNS = ("last_run", "measured_at")
"""The column of a list that names the time of a row's run or measurement."""
NEVER = datetime.min.replace(tzinfo=UTC)
MAX_EDITS = 500
"""The lines the base branch may have removed and added in one file for the place of a change in it to be judged; the
time of the comparison grows with the square of them."""

LISTS = frozenset(
    {
        "docs/test-results.csv",
        "docs/response-times.csv",
        "docs/platform/test-results.csv",
        "docs/platform/measurements/response-times.csv",
    }
)
"""The paths of a list of test runs or response times (`agent_hub.pulls.lists`), the same for every repository."""

Row = tuple[str, ...]
Entry = tuple[str, str]
"""The mode and the blob ID of a file at a commit."""
Entries = tuple[Entry | None, Entry | None, Entry | None, Entry | None]
"""A file at the old merge base, the reviewed head, the new merge base and the new head; None where it is absent."""


@dataclass(frozen=True)
class File:
    """One changed file of an own change, as a comparison names it; `patch` None when it names none."""

    name: str
    status: str
    previous: str | None = None
    patch: str | None = None

    @property
    def base_name(self) -> str:
        """The name of the file at the merge base."""
        return self.name if self.previous is None else self.previous


@dataclass(frozen=True)
class Difference:
    """What two own changes leave open (`difference`): the files that changed, the lists still to be judged by their
    rows (`rows_kept`) and the files with the same patch whose place is still to be judged (`placed`)."""

    changed: tuple[str, ...]
    lists: tuple[str, ...]
    moved: tuple[File, ...]


def hunks(patch: str) -> tuple[str, ...]:
    """The lines of a patch, each hunk's header without its line numbers and heading."""
    return tuple("@@" if HUNK.match(line) else line for line in patch.split("\n"))


def placed(file: File, old_base: str, new_base: str) -> bool:
    """Whether each hunk of the file's patch has the same place in the file's texts at the two merge bases: its
    unchanged and removed lines, together, stand exactly once in both, among lines the base branch left alone
    (`_stays`)."""
    parts: list[list[str]] = []
    for line in (file.patch or "").split("\n"):
        if HUNK.match(line):
            parts.append([])
        elif parts and line[:1] in (" ", "-"):
            parts[-1].append(line[1:])
    old, new = old_base.split("\n"), new_base.split("\n")
    edits = _edits(old, new, MAX_EDITS)
    return bool(parts) and edits is not None and all(_stays(old, new, part, edits) for part in parts)


def _stays(old: list[str], new: list[str], part: list[str], edits: int) -> bool:
    """Whether the lines `part` stand once in both texts, at the same place. Two things have to hold, because the base
    branch may have changed the reviewed place while the same lines stand elsewhere:

    - the base branch left the lines around them alone, on each side up to a line that stands only once in both texts
      or to the end of the file (`_untouched`);
    - every shortest line diff of the two texts, of `edits` lines, leaves them where they are: a diff that matches none
      of them with itself is longer."""
    first, second = _places(old, part), _places(new, part)
    if len(first) != 1 or len(second) != 1:
        return False
    counts, counts_now = Counter(old), Counter(new)
    single = {line for line, count in counts.items() if count == counts_now[line] == 1}
    at, now, size = first[0], second[0], len(part)
    return (
        _untouched(old[:at][::-1], new[:now][::-1], single)
        and _untouched(old[at + size :], new[now + size :], single)
        and _edits(old, new, edits, (at, now, size)) is None
    )


def _edits(old: list[str], new: list[str], most: int, apart: tuple[int, int, int] = (0, 0, 0)) -> int | None:
    """The lines a shortest diff of two texts removes and adds (Myers' greedy algorithm), None for more than `most`.
    With `apart`, a place in each text and its number of lines, no line there is matched with itself."""
    place, place_now, size = apart
    furthest = {1: 0}
    for edits in range(most + 1):
        for diagonal in range(-edits, edits + 1, 2):
            if diagonal == -edits or (diagonal != edits and furthest[diagonal - 1] < furthest[diagonal + 1]):
                line = furthest[diagonal + 1]
            else:
                line = furthest[diagonal - 1] + 1
            kept = range(place, place + size) if diagonal == place - place_now else range(0)
            while (
                line < len(old)
                and line - diagonal < len(new)
                and old[line] == new[line - diagonal]
                and line not in kept
            ):
                line += 1
            if line >= len(old) and line - diagonal >= len(new):
                return edits
            furthest[diagonal] = line
    return None


def _untouched(old: list[str], new: list[str], single: set[str]) -> bool:
    """Whether two texts, read away from a place, are the same up to a line of `single` or to the end of both."""
    for line, line_now in zip_longest(old, new):
        if line != line_now:
            return False
        if line in single:
            return True
    return True


def _places(text: list[str], part: list[str]) -> list[int]:
    """Where the lines `part` stand together in `text`; none for no lines."""
    if not part:
        return []
    starts = range(len(text) - len(part) + 1)
    return [at for at in starts if text[at] == part[0] and text[at : at + len(part)] == part]


def is_entry(name: str) -> bool:
    """Whether a path is an entry in the folder of a list (`agent_hub.pulls.list_entries`)."""
    return name.endswith(".csv") and f"{name.rpartition('/')[0]}.csv" in LISTS


def _alike(before: File, after: File) -> bool:
    return (before.status, before.previous) == (after.status, after.previous)


def same_patch(before: File, after: File) -> bool:
    """The same change with the same context (module docstring, "Any file"); False without both patches."""
    if not _alike(before, after) or before.patch is None or after.patch is None:
        return False
    return hunks(before.patch) == hunks(after.patch)


def common(before: Sequence[File], after: Sequence[File]) -> tuple[File, ...]:
    """The files whose `Entries` the caller reads for `difference`: those both own changes have with the same status and
    earlier name, as the later one names them, and a list only one of them modified, because the base branch may have
    brought all its rows. A file of an added or removed status is absent at the merge bases or at the heads."""
    first, second = {file.name: file for file in before}, {file.name: file for file in after}
    both = [file for file in after if file.name in first and _alike(first[file.name], file)]
    lone = [file for file in (*before, *after) if (file.name in first) != (file.name in second)]
    return (*both, *(file for file in lone if file.name in LISTS and file.status == "modified"))


def difference(before: Sequence[File], after: Sequence[File], entries: Mapping[str, Entries]) -> Difference:
    """What two own changes leave open, with the `entries` of the files they have in `common`; with nothing in
    `changed`, `lists` and `moved` the own change is the same."""
    first = {file.name: file for file in before}
    second = {file.name: file for file in after}
    shared = {file.name for file in common(before, after)} & entries.keys()
    changed: list[str] = []
    rows: list[str] = []
    moved: list[File] = []
    for name in sorted(first.keys() | second.keys()):
        if name not in second and first[name].status == "removed" and is_entry(name):
            continue
        if name not in shared or not same_modes(entries[name]):
            changed.append(name)
            continue
        found = entries[name]
        if name not in first or name not in second:
            (rows if regular(found) else changed).append(name)
            continue
        old, new = first[name], second[name]
        if same_contents(found) and (same_patch(old, new) or (old.patch is None and new.patch is None)):
            continue
        elif not regular(found):
            changed.append(name)
        elif name in LISTS:
            rows.append(name)
        elif same_patch(old, new):
            moved.append(new)
        else:
            changed.append(name)
    return Difference(tuple(changed), tuple(rows), tuple(moved))


def same_modes(found: Entries) -> bool:
    """Whether a file has the same mode at both heads and at both merge bases."""
    old_base, reviewed, new_base, head = (None if entry is None else entry[0] for entry in found)
    return reviewed == head and old_base == new_base


def regular(found: Entries) -> bool:
    """Whether a file is a regular one wherever it is there: no symbolic link (`120000`) and no submodule (`160000`)."""
    return all(entry is None or entry[0].startswith("100") for entry in found)


def same_contents(found: Entries) -> bool:
    """Whether a file has the same content at both heads and at both merge bases, by its blob IDs."""
    old_base, reviewed, new_base, head = (None if entry is None else entry[1] for entry in found)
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
