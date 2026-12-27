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
- **A file both sides changed near each other**, so that its patch or the place of a hunk is no longer the same: it is
  the same change while the new head holds exactly the automatic merge of the reviewed file and the base branch's
  (`automatic`). A conflict has no such merge, so a resolution by hand is another change, and so is a line added to a
  clean one.
- **A CSV file** (`is_list`, any path in every repository): judged row by row over the four contents (`rows_kept`), so a
  conflict only in it keeps the review. A row the pull request did not change is the base's, and one only the pull
  request changed is its own. Of one both changed a list of results (its header is one of `LISTS`) holds what the
  script of the list makes of the conflict (`--resolve` of `scripts/last_test_results.py` and
  `scripts/response_times.py`): the newer run, and `ignored_until` follows the row (`_until`). Where the list
  alone does not say it, in every other CSV file as well, the row of either side stands there. A row of neither side is
  another change, and so is any change of the first row, whichever side made it: it may be a header or a row, and only
  a list of results may get or lose its column `ignored_until`. No list is named here: the kinds the platform merges by
  itself stand in `agent_runner.github.merge_lists.FORMS` alone, and a test holds this module to what it writes.
- **An entry of a list** (`is_entry`, ADR-3245) that the reviewed change removed and the later one does not name: it is
  absent at the new merge base and at the new head, or stands at both. The first is no change, because the base branch
  removed it as well; the second one brought it back and is another change. The caller reads which (`removed`).
- Everything else, a resolved conflict in any other file included, is another change.
"""

from __future__ import annotations

import csv
import io
import math
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import zip_longest

HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@")
ENTRY = re.compile(r"(?:.*/)?(?:test-results|response-times)/\d{8}T\d{6}Z-[0-9a-f]{8}\.csv", re.ASCII)
"""The path of an entry of a list: its folder is named after the list (ADR-3245)."""
TIME_COLUMNS = ("last_run", "measured_at")
"""The column of a list that names the time of a row's run or measurement."""
RUNS = ("test", "last_run", "duration_seconds", "cpu_cores", "result")
TIMES = ("endpoint", "duration_ms", "measured_at")
LISTS = (RUNS, TIMES, ("endpoint", "requests", "over_100_ms", "measured_at"))
"""The headers of the lists of results the scripts write, each without `ignored_until`, which the last one never has.
Every other file is compared row by row alone."""
UNTIL = "ignored_until"
"""The last column of the lists that have one; a row may leave it out."""
MOMENT = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d{3})?Z", re.ASCII)
"""A time of a measurement as its script writes it, with or without milliseconds; the script reads more forms."""
RUN_TIME = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", re.ASCII)
"""The only form of a time of a run (`TIME_FORM` of `scripts/last_test_results.py`): the script compares the texts."""
FAST = 100.0
"""A measurement in ms up to this one is a good result (`BOUND_MS` of `scripts/response_times.py`)."""
NEVER = datetime.min.replace(tzinfo=UTC)
MAX_EDITS = 500
"""The lines the base branch may have removed and added in one file for the place of a change in it to be judged; the
time of the comparison grows with the square of them."""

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
    """What two own changes leave open (`difference`): the files that changed, the CSV files still to be judged by
    their rows (`rows_kept`), the files with the same patch whose place is still to be judged (`placed`, else
    `automatic`), those with another patch, which may still be an automatic merge (`automatic`), and the entries of a
    list only the reviewed change removed, which have to be absent at the new merge base."""

    changed: tuple[str, ...]
    lists: tuple[str, ...]
    moved: tuple[File, ...]
    merged: tuple[str, ...] = ()
    removed: tuple[str, ...] = ()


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


def automatic(old_base: str, reviewed: str, new_base: str, head: str) -> bool:
    """Whether a file at the new head is the automatic merge of its four contents: of what the reviewed head and the new
    merge base each changed since the old merge base, line by line. As in Git a line both sides left alone has to stand
    between two changes; here it has to be a line nobody can mistake, one that is not blank and stands only once in all
    three texts. Lines that repeat can be matched in more than one way, so the merge has to come out the same with every
    pair of the first and the last shortest diff of each side. False for a conflict, for a side with more than
    `MAX_EDITS` changed lines and for a file that is empty anywhere."""
    if not (old_base and reviewed and new_base and head):
        return False
    old, own, new = _lines(old_base), _lines(reviewed), _lines(new_base)
    mine, theirs = _matches(old, own), _matches(old, new)
    if not mine or not theirs:
        return False
    single = [Counter(text) for text in (old, own, new)]
    sure = {line for line in single[0] if line.strip() and all(count[line] == 1 for count in single)}
    found = _lines(head)
    return all(_merge(old, (own, new), (one, two), sure) == found for one in mine for two in theirs)


def _lines(text: str) -> list[str]:
    """The lines of a text with their line feeds, so a last line without one is another line."""
    *lines, last = text.split("\n")
    return [f"{line}\n" for line in lines] + ([last] if last else [])


def _matches(old: list[str], new: list[str]) -> list[list[int]]:
    """For each line of `old` its place in `new`, -1 for none, by a shortest diff read from the start and by one read
    from the end; none for more than `MAX_EDITS` lines."""
    first, last = _matched(old, new), _matched(old[::-1], new[::-1])
    if first is None or last is None:
        return []
    return [first, [-1 if at < 0 else len(new) - 1 - at for at in reversed(last)]]


def _matched(old: list[str], new: list[str]) -> list[int] | None:
    """The places of the lines of `old` in `new` by Myers' greedy algorithm, None for more than `MAX_EDITS` lines."""
    furthest = {1: 0}
    steps: list[dict[int, int]] = []
    for edits in range(MAX_EDITS + 1):
        steps.append(dict(furthest))
        for diagonal in range(-edits, edits + 1, 2):
            line = _start(furthest, edits, diagonal)
            while line < len(old) and line - diagonal < len(new) and old[line] == new[line - diagonal]:
                line += 1
            furthest[diagonal] = line
            if line >= len(old) and line - diagonal >= len(new):
                return _back(steps, len(old), len(new))
    return None


def _start(furthest: Mapping[int, int], edits: int, diagonal: int) -> int:
    """Where a step of Myers' algorithm enters a diagonal: after an added line or after a removed one."""
    if diagonal == -edits or (diagonal != edits and furthest[diagonal - 1] < furthest[diagonal + 1]):
        return furthest[diagonal + 1]
    return furthest[diagonal - 1] + 1


def _back(steps: Sequence[Mapping[int, int]], size: int, size_now: int) -> list[int]:
    """The matched lines of the path that ended at the end of both texts, read back through its steps."""
    found = [-1] * size
    line, line_now = size, size_now
    for edits in range(len(steps) - 1, -1, -1):
        furthest, diagonal = steps[edits], line - line_now
        start = _start(furthest, edits, diagonal) if edits else 0
        while line > start:
            line, line_now = line - 1, line_now - 1
            found[line] = line_now
        # before the matched lines of the step came one added line or one removed line
        if start == furthest.get(diagonal + 1) and (diagonal == -edits or start != furthest.get(diagonal - 1, -2) + 1):
            line_now -= 1
        else:
            line -= 1
    return found


def _merge(
    old: list[str], sides: tuple[list[str], list[str]], places: tuple[list[int], list[int]], sure: set[str]
) -> list[str] | None:
    """The merge of two sides by the places of the lines of `old` in them, None for a conflict (`automatic`)."""
    (own, new), (mine, theirs) = sides, places
    out: list[str] = []
    at = at_own = at_new = 0
    for start, end in [*_common(old, mine, theirs, sure), (len(old), len(old))]:
        stop_own, stop_new = (mine[start], theirs[start]) if start < len(old) else (len(own), len(new))
        before, one, two = old[at:start], own[at_own:stop_own], new[at_new:stop_new]
        if two in (one, before):
            out += one
        elif one == before:
            out += two
        else:
            return None
        out += old[start:end]
        at, at_own, at_new = end, stop_own + end - start, stop_new + end - start
    return out


def _common(old: list[str], mine: list[int], theirs: list[int], sure: set[str]) -> list[tuple[int, int]]:
    """The runs of lines both sides left alone, together, that hold a line of `sure`."""
    runs: list[tuple[int, int]] = []
    start = 0
    for at in range(1, len(old) + 1):
        if at < len(old) and all(0 <= places[at - 1] == places[at] - 1 for places in (mine, theirs)):
            continue
        if mine[start] >= 0 and theirs[start] >= 0 and any(line in sure for line in old[start:at]):
            runs.append((start, at))
        start = at
    return runs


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


def is_list(file: File) -> bool:
    """Whether a file is judged by its rows: a CSV file that kept its name."""
    return file.previous is None and file.name.lower().endswith(".csv")


def is_entry(name: str) -> bool:
    """Whether a path is an entry of a list, by its folder and the name every entry has
    (`agent_hub.pulls.list_entries`)."""
    return ENTRY.fullmatch(name) is not None


def _alike(before: File, after: File) -> bool:
    return (before.status, before.previous) == (after.status, after.previous)


def same_patch(before: File, after: File) -> bool:
    """The same change with the same context (module docstring, "Any file"); False without both patches."""
    if not _alike(before, after) or before.patch is None or after.patch is None:
        return False
    return hunks(before.patch) == hunks(after.patch)


def common(before: Sequence[File], after: Sequence[File]) -> tuple[File, ...]:
    """The files whose `Entries` the caller reads for `difference`: those both own changes have with the same status and
    earlier name, as the later one names them, and a CSV file only one of them modified, because the base branch may
    have brought all its rows. A file of an added or removed status is absent at the merge bases or at the heads."""
    first, second = {file.name: file for file in before}, {file.name: file for file in after}
    both = [file for file in after if file.name in first and _alike(first[file.name], file)]
    lone = [file for file in (*before, *after) if (file.name in first) != (file.name in second)]
    return (*both, *(file for file in lone if is_list(file) and file.status == "modified"))


def difference(before: Sequence[File], after: Sequence[File], entries: Mapping[str, Entries]) -> Difference:
    """What two own changes leave open, with the `entries` of the files they have in `common`; with nothing in
    `changed`, `lists`, `moved`, `merged` and `removed` the own change is the same."""
    first = {file.name: file for file in before}
    second = {file.name: file for file in after}
    shared = {file.name for file in common(before, after)} & entries.keys()
    changed: list[str] = []
    rows: list[str] = []
    moved: list[File] = []
    merged: list[str] = []
    removed: list[str] = []
    for name in sorted(first.keys() | second.keys()):
        if name not in second and first[name].status == "removed" and is_entry(name):
            removed.append(name)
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
        elif is_list(new):
            rows.append(name)
        elif same_patch(old, new):
            moved.append(new)
        elif new.status == "modified" and None not in (old.patch, new.patch):
            merged.append(name)
        else:
            changed.append(name)
    return Difference(tuple(changed), tuple(rows), tuple(moved), tuple(merged), tuple(removed))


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


def _table(text: str) -> list[Row] | None:
    """The rows of a CSV file, its header first; None for one that does not read."""
    try:
        return [tuple(row) for row in csv.reader(io.StringIO(text, newline=""), strict=True) if row]
    except csv.Error:
        return None


def _name(tables: Sequence[Sequence[Row]], most: int | None = None) -> int | None:
    """How many columns name a row: the fewest first ones that stand only once in each table, None for a row twice or
    for more columns than `most`."""
    columns = max((len(row) for table in tables for row in table), default=1)
    for width in range(1, (columns if most is None else most) + 1):
        if all(len({row[:width] for row in table}) == len(table) for table in tables):
            return width
    return None


def _time(row: Row, column: int, form: re.Pattern[str] | None = MOMENT) -> datetime | None:
    """The time of a row, `NEVER` for a run that never was, None for one that does not read or has not the `form`."""
    text = row[column] if column < len(row) else ""
    if text == "0":
        return NEVER
    if form is not None and not form.fullmatch(text):
        return None
    try:
        found = datetime.fromisoformat(text)
        return None if found.tzinfo is None else max(found.astimezone(UTC), NEVER + timedelta.resolution)
    except (ValueError, OverflowError):
        return None


def _merged_row(old: Row | None, own: Row | None, new: Row | None, header: Row) -> tuple[Row | None, ...]:
    """The rows that may stand at the new head for one name (None: no row), an empty tuple where nobody can tell: `old`
    the row of the old merge base, `own` of the reviewed head, `new` of the new merge base."""
    if own is None or new is None:
        if own == old:
            return (new,)
        # one side removed the row: it is gone while the other one left it as it was
        return (own,) if new == old else ()
    mine, theirs, before = own[:-1], new[:-1], None if old is None else old[:-1]
    ahead, ahead_now = _ahead(own, header), _ahead(new, header)
    won: Row | None
    both = own not in (new, old) and new != old
    if both and None in _times(own, new, header):
        return ((),)  # a script may still read the time, so neither row is known to be the newer one: none may stand
    if both and header[:-1] == TIMES:
        return _measurements(old, own, new, header)
    if ahead != ahead_now and NEVER not in _times(own, new, header):  # a wrong clock gives way to a real run
        won = new if ahead else own
    elif theirs in (mine, before):
        won = own
    else:
        won = new if mine == before else _newer(own, new, header)
    return () if won is None else ((*won[:-1], _until(old, own, new, won, header)),)


def _measurements(old: Row | None, own: Row, new: Row, header: Row) -> tuple[Row, ...]:
    """The row of a measurement both sides changed as its script keeps it, which compares both in one form."""
    before, mine, theirs = _written(old, header), _written(own, header), _written(new, header)
    assert mine is not None
    assert theirs is not None
    won = _newer(mine, theirs, header)
    return () if won is None else ((*won[:-1], _until(before, mine, theirs, won, header)),)


def _platform_merge(texts: tuple[str, ...], tables: Sequence[list[Row]]) -> bool:
    """Whether the last of four lists of measurements is the whole one the platform's own merge makes of the three
    before it. It differs from the script's in a row only one side measured, which stays also with an older time
    (`_time_wins` of `merge_lists`); it merges a list as a whole or not at all."""
    header = (*TIMES, UNTIL)
    if any("\r" in text or text.partition("\n")[0] not in (",".join(header), ",".join(TIMES)) for text in texts):
        return False
    full = [rows for table in tables if (rows := _full(table[1:], header)) is not None]
    if len(full) != len(tables) or not all(_mergeable(row, header) for rows in full for row in rows.values()):
        return False
    if tables[3][0] != max(tables[1][0], tables[2][0], key=len):
        return False
    old_rows, own_rows, new_rows, found = full
    merged: dict[Row, Row] = {}
    for name in own_rows.keys() | new_rows.keys():
        before, mine, theirs = old_rows.get(name), own_rows.get(name), new_rows.get(name)
        if mine is None or theirs is None:
            left = mine or theirs
            if left is None or before not in (None, left):
                return False
            if before is None:
                merged[name] = left
            continue
        measured = None if before is None else before[:-1]
        if measured != mine[:-1] != theirs[:-1] != measured:
            return False  # both sides measured it
        won = mine if theirs[:-1] in (mine[:-1], measured) else theirs
        merged[name] = (*won[:-1], _until(before, mine, theirs, won, header))
    return merged == found


def _mergeable(row: Row, header: Row) -> bool:
    """Whether the platform merges a list with this measurement: each time has its one form, that of the measurement
    milliseconds and `ignored_until` whole seconds."""
    until = not row[-1] or _time(row, len(row) - 1, RUN_TIME) not in (None, NEVER)
    return until and None not in _times(row, row, header) and _written(row, header) == row


def _times(own: Row, new: Row, header: Row) -> tuple[datetime | None, datetime | None]:
    """The times of two rows, None for one its script does not read."""
    column = next(header.index(name) for name in TIME_COLUMNS if name in header)
    form = RUN_TIME if "result" in header else MOMENT
    mine, theirs = _time(own, column, form), _time(new, column, form)
    if header[:-1] != TIMES:
        return mine, theirs
    return mine if _measured(own, mine) else None, theirs if _measured(new, theirs) else None


def _measured(row: Row, at: datetime | None) -> bool:
    """Whether the duration of a measurement is a number of ms, and `0` for one never made alone."""
    try:
        value = float(row[1])
    except ValueError:
        return False
    return math.isfinite(value) and value >= 0 and (row[1] == "0") == (at == NEVER)


def _newer(own: Row, new: Row, header: Row) -> Row | None:
    """The newer of two rows, None where the list alone does not say which one its script keeps; of one time the failed
    run, else the own one, or the slower measurement, else the one of the base."""
    mine, theirs = _times(own, new, header)
    assert mine is not None
    assert theirs is not None
    if mine != theirs:
        now = datetime.now(UTC)
        if "result" not in header and NEVER not in (mine, theirs) and (mine > now) != (theirs > now):
            return own if theirs > now else new  # a measurement of a wrong clock is older than every other one
        return own if mine > theirs else new
    return _of_one_time(own, new, header)


def _of_one_time(own: Row, new: Row, header: Row) -> Row | None:
    """The row that stays of two of one time (`_newer`)."""
    if "result" in header:
        at = header.index("result")
        return new if new[at] == "fail" != own[at] else own
    if "duration_ms" not in header:
        return None  # of two counts of requests the script asks the list of measurements beside it
    at = header.index("duration_ms")
    return own if float(own[at]) > float(new[at]) else new  # both are numbers (`_measured`)


def _ahead(row: Row, header: Row) -> bool:
    """Whether a test run that did not fail has a time in the future, in any form that names one."""
    if "result" not in header or row[header.index("result")] == "fail":
        return False
    at = _time(row, next(header.index(name) for name in TIME_COLUMNS if name in header), None)
    return at is not None and at > datetime.now(UTC)


def _until(old: Row | None, own: Row, new: Row, won: Row, header: Row) -> str:
    """The `ignored_until` of the row (`kept_until` in `scripts/response_times.py`): a good result that replaces another
    one brings its own, else the side that changed the time decides, and the later time when both did."""
    if _good(won, header) and own[:-1] != new[:-1]:
        return won[-1]
    before = "" if old is None else old[-1]
    if own[-1] == before:
        return new[-1]
    return own[-1] if new[-1] == before else max(own[-1], new[-1])


def _good(row: Row, header: Row) -> bool:
    if "result" in header:
        return row[header.index("result")] == "pass"
    if "duration_ms" not in header or _times(row, row, header)[0] in (None, NEVER):  # nothing was measured
        return False
    return float(row[header.index("duration_ms")]) <= FAST


def _full(rows: Sequence[Row], header: Row) -> dict[Row, Row] | None:
    """The rows of a list of results by their name, each with a last value for `ignored_until`, which a row of a list
    that has the column may leave out; None for a name twice and for a row of another width."""
    width = len(header) - 1
    widths = (width, len(header)) if _dated(header) else (width,)
    whole = [(*row[:width], row[width] if len(row) > width else "") for row in rows if len(row) in widths]
    found = {row[:1]: row for row in whole}
    return found if len(found) == len(rows) else None


def _written(row: Row | None, header: Row | None) -> Row | None:
    """A row as its script writes it: the time of a measurement with milliseconds. A time of another form and every
    other row stay as they are."""
    if not row or header is None or header[:-1] != TIMES:
        return row
    at = _time(row, 2)
    if at is None or at == NEVER:
        return row
    return (*row[:2], f"{at.replace(tzinfo=None).isoformat(timespec='milliseconds')}Z", *row[3:])


def _dated(header: Row) -> bool:
    """Whether a list of results may have the column `ignored_until`: a list of runs or of measurements as the scripts
    write it. In every other file a value more is another row."""
    return header[:-1] in (RUNS, TIMES)


def rows_kept(old_base: str, reviewed: str, new_base: str, head: str) -> bool:
    """Whether a CSV file at the new head holds both sides (module docstring, "A CSV file"), from its four contents. One
    that does not read holds them only as the automatic merge of its lines; the lines of one that reads decide nothing,
    because a row may have several."""
    if not _breaks(head) <= _breaks(reviewed) | _breaks(new_base):
        return False
    tables = [_table(text) for text in (old_base, reviewed, new_base, head)]
    found = [table for table in tables if table is not None]
    if len(found) != len(tables):
        return automatic(old_base, reviewed, new_base, head)
    texts = (old_base, reviewed, new_base, head)
    return _holds(found[0], found[1], found[2], found[3]) or _platform_merge(texts, found)


def _breaks(text: str) -> set[str]:
    """What the rows do not show although a reader of the file may refuse it: a blank first line, a carriage return."""
    return {name for name, there in (("blank", text.startswith(("\n", "\r"))), ("return", "\r" in text)) if there}


def _holds(old: list[Row], own: list[Row], new: list[Row], now: list[Row]) -> bool:
    """`rows_kept` over the rows. The three sides alone say what names a row: a name the new head has twice is a row
    neither side has, never a longer name. The first row is the same everywhere, because nobody can tell a header from
    a row; in a list of results it is the longer one of both sides, because the scripts keep the column `ignored_until`
    while one side has it."""
    header = _results(old, own, new)
    firsts = [table[:1] for table in (old, own, new)] if header is None else [max(own[:1], new[:1], key=_width)]
    if any(first != now[:1] for first in firsts):
        return False
    sides, rows = [table[1:] for table in (old, own, new)], now[1:]
    width = 1 if header is not None else _name((old, own, new))  # the first row counts: it may be one like the others
    if header is None and _replaced(sides, width):
        return False
    if width is None:
        return _counted(sides[0], sides[1], sides[2], rows)
    if _name((rows if header is not None else now,), width) is None:
        return False
    if header is None:
        tables: list[dict[Row, Row] | None] = [{row[:width]: row for row in table} for table in (*sides, rows)]
    else:
        tables = [_full(table, header) for table in (*sides, rows)]
    full = [table for table in tables if table is not None]
    return len(full) == len(tables) and _each(full, header)


def _width(rows: list[Row]) -> int:
    return max(map(len, rows), default=0)


def _replaced(sides: list[list[Row]], width: int | None) -> bool:
    """Whether both sides took the same row out and each put other ones in: nobody can tell whether these are one row
    both renamed, a conflict, or two."""
    old, own, new = (Counter(row[:width] for row in table) for table in sides)
    mine, theirs = own - old, new - old
    return bool((old - own) & (old - new) and mine and theirs) and mine != theirs


def _each(tables: list[dict[Row, Row]], header: Row | None) -> bool:
    """Whether each row of the last table is the one the three sides before it give."""
    old_rows, own_rows, new_rows, found = tables
    added, added_now = own_rows.keys() - old_rows.keys(), new_rows.keys() - old_rows.keys()
    for name in old_rows.keys() | own_rows.keys() | new_rows.keys() | found.keys():
        before, mine, theirs = old_rows.get(name), own_rows.get(name), new_rows.get(name)
        if header is None and before is None and None not in (mine, theirs) and mine != theirs:
            return False  # one name both sides added with another content: these may be two rows
        rows = _merged_row(before, mine, theirs, header) if header is not None else _one_side(before, mine, theirs)
        # a row one side changed and the other took out while it put others in: one of those may be this row renamed
        renamed = not rows and ((mine is None and added) or (theirs is None and added_now))
        kept = (None,) if renamed else rows or (mine, theirs)
        if _written(found.get(name), header) not in [_written(row, header) for row in kept]:
            return False
    return True


def _results(*tables: list[Row]) -> Row | None:
    """The header of a list of results with `ignored_until` last, None for another file: the three sides start with it,
    with or without that column, it is one of `LISTS`, and their rows have its width and a name each."""
    first = min((table[0] if table else () for table in tables), key=len)
    header = first if first[-1:] == (UNTIL,) else (*first, UNTIL)
    if header[:-1] not in LISTS:
        return None
    forms = (header, header[:-1]) if _dated(header) else (header[:-1],)
    if any(table[0] not in forms or _full(table[1:], header) is None for table in tables):
        return None
    return header


def _one_side(old: Row | None, own: Row | None, new: Row | None) -> tuple[Row | None, ...]:
    """The row only one side changed (a tuple of it), an empty tuple where both did."""
    if own in (old, new):
        return (new,)
    return (own,) if new == old else ()


def _counted(old: list[Row], own: list[Row], new: list[Row], now: list[Row]) -> bool:
    """`_holds` for a file with a row twice: how often each row stands there is the count of the side that changed
    it."""
    before, mine, theirs, found = (Counter(table) for table in (old, own, new, now))
    for row in before.keys() | mine.keys() | theirs.keys() | found.keys():
        kept = {theirs[row]} if mine[row] == before[row] else {mine[row]}
        if mine[row] != before[row] != theirs[row]:
            kept = {mine[row], theirs[row]}
        if found[row] not in kept:
            return False
    return True
