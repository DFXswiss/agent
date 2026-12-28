"""Whether one merge of the base branch leaves the own change of a pull request as it was (ADR-2930): the comparison
behind the carry-over of a review to a head that only takes the base branch in or changes CSV files (ADR-3588).

The two heads compared are the first parent of the merge, called the reviewed head here, and the merge itself, called
the new head. The own change of the first is its diff against the merge base of the two parents, called the old merge
base; that of the second is its diff against the merged commit of the base branch, called the new merge base. So these
are the four trees Git merged, and each merge between two heads is judged by its own. This module compares the two
changes file by file and reads nothing itself: the hub hands it GitHub's comparisons (`agent_hub.pulls.review_carry`),
a check by hand hands it the diffs of a clone (`scripts/review_carry_proof.py`), so both give the same answer. It
imports only the standard library, so the script runs without an installed hub.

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
- **A CSV file** (`is_list`, any path in every repository) is no change, whatever its rows say (ADR-3588): a commit that
  adds, edits or removes one and a conflict in one keep the review. Only a plain data file is free (`data`): one that is
  a program, a link or a submodule at any of the commits is judged as every file.
- **A rename** only one of the two changes names, and every one from or to a CSV file, is read as what Git holds, one
  file removed and one added (`plain`), so neither path is out of sight: a program moved over a Markdown file that was
  in conflict is a removed program.
- **A Markdown file** (`is_markdown`) that is not the same by the rules above is no change while it was in conflict in
  the merge, however the conflict was resolved (ADR-3588): both sides changed it since the old merge base and their
  changes have no merge without a decision (`conflicted`). It has to be a plain data file as well. One edited beside a
  merge that conflicts elsewhere, or not in conflict in this very merge, is another change.
- Everything else, a resolved conflict in any other file included, is another change.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from itertools import zip_longest

HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@")
MAX_EDITS = 500
"""The lines the base branch may have removed and added in one file for the place of a change in it to be judged; the
time of the comparison grows with the square of them."""
REGULAR = "100644"
"""The mode of a file that is neither a program nor a link nor a submodule."""
OPEN = "open"
"""The status of a file only one of two own changes names, or both in another way: it may be absent at any commit."""
AUTOMATIC, CONFLICT = "automatic", "conflict"
"""What proves a file both sides changed (`resolved`)."""
Entry = tuple[str, str]
"""The mode and the blob ID of a file at a commit."""
Entries = tuple[Entry | None, ...]
"""A file at the old merge base, the reviewed head, the new merge base and the new head, or at the parent of a commit
and at the commit; None where it is absent."""


@dataclass(frozen=True)
class File:
    """One changed file of an own change, as a comparison names it; `patch` None when it names none. `moved` marks the
    earlier name of a renamed file (`plain`)."""

    name: str
    status: str
    previous: str | None = None
    patch: str | None = None
    moved: bool = False

    @property
    def base_name(self) -> str:
        """The name of the file at the merge base."""
        return self.name if self.previous is None else self.previous


@dataclass(frozen=True)
class Difference:
    """What two own changes leave open (`difference`): the files that changed, the CSV files that differ, which is no
    change, the files with the same patch whose place is still to be judged (`placed`, else `resolved`), those with
    another patch (`resolved`), and the Markdown files only a conflict explains (`conflicted`)."""

    changed: tuple[str, ...]
    lists: tuple[str, ...]
    moved: tuple[File, ...]
    merged: tuple[File, ...] = ()
    markdown: tuple[File, ...] = ()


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


def conflicted(old_base: str | None, reviewed: str | None, new_base: str | None) -> bool:
    """Whether a merge of the new merge base into the reviewed head conflicts in a file, from its texts there and at the
    old merge base, None where it is absent. Both sides have to have changed it, each in its own way: added it with
    another text, one removed it, or, line by line, both changed the same lines or lines side by side. Other than in
    `automatic` any line both sides left alone stands between two changes, as in Git, and each pair of the first and the
    last shortest diff of each side has to conflict. So this is never merely "not proved to be a clean merge": where
    neither can be told, also with more than `MAX_EDITS` changed lines, both are False."""
    if reviewed in (old_base, new_base) or new_base == old_base:
        return False
    if old_base is None or reviewed is None or new_base is None:
        return True
    old, own, new = _lines(old_base), _lines(reviewed), _lines(new_base)
    mine, theirs = _matches(old, own), _matches(old, new)
    if not mine or not theirs:
        return False
    return all(_merge(old, (own, new), (one, two), frozenset(old)) is None for one in mine for two in theirs)


def resolved(file: File, texts: Sequence[str | None], found: Entries) -> str | None:
    """What proves that a file both sides changed is no change of the pull request's own, from its four texts and
    entries (under its earlier name at the merge bases): `AUTOMATIC`, the automatic merge of both, or `CONFLICT`, a
    Markdown file that is a plain data file and was in conflict; None when neither does."""
    old_base, reviewed, new_base, head = texts
    if file.previous is None and automatic(old_base or "", reviewed or "", new_base or "", head or ""):
        return AUTOMATIC
    return CONFLICT if is_markdown(file) and data(found) and conflicted(old_base, reviewed, new_base) else None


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
    old: list[str], sides: tuple[list[str], list[str]], places: tuple[list[int], list[int]], sure: Collection[str]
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


def _common(old: list[str], mine: list[int], theirs: list[int], sure: Collection[str]) -> list[tuple[int, int]]:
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


def _csv(name: str) -> bool:
    return name.lower().endswith(".csv")


def is_list(file: File) -> bool:
    """Whether a file is a CSV file and was no other kind of file before."""
    return _csv(file.name) and _csv(file.base_name)


def is_markdown(file: File) -> bool:
    """Whether a file is a Markdown file and was no other kind of file before."""
    return file.name.endswith(".md") and file.base_name.endswith(".md")


def plain(files: Sequence[File], other: Sequence[File] = ()) -> tuple[File, ...]:
    """A change with its renames as the two files Git holds, the earlier name removed and the new one added, but for a
    rename the change `other` names in the same way and that touches no CSV file. Whether GitHub names a rename depends
    on how alike the two texts are, and the earlier path of a rename only one change names would be judged nowhere."""
    same = {(file.name, file.status, file.previous) for file in other}
    found: list[File] = []
    for file in files:
        lists = _csv(file.name) or _csv(file.base_name)
        if file.previous is None or ((file.name, file.status, file.previous) in same and not lists):
            found.append(file)
            continue
        if file.status == "renamed":
            found.append(File(file.previous, "removed", moved=True))
        found.append(File(file.name, "added"))
    return tuple(found)


def _alike(before: File, after: File) -> bool:
    return (before.status, before.previous) == (after.status, after.previous)


def same_patch(before: File, after: File) -> bool:
    """The same change with the same context (module docstring, "Any file"); False without both patches."""
    if not _alike(before, after) or before.patch is None or after.patch is None:
        return False
    return hunks(before.patch) == hunks(after.patch)


def common(before: Sequence[File], after: Sequence[File]) -> tuple[File, ...]:
    """The files whose `Entries` the caller reads for `difference`, both changes `plain`: those both have with the same
    status and earlier name, as the later one names them, and every other CSV and Markdown file as `OPEN`, because the
    base branch may have brought all of it. A file of an added or removed status is absent at the merge bases or at the
    heads."""
    first, second = {file.name: file for file in before}, {file.name: file for file in after}
    both = [file for file in after if file.name in first and _alike(first[file.name], file)]
    names = {file.name for file in both}
    lone = [name for name in {**first, **second} if name not in names]
    files = [File(name, OPEN) for name in lone]
    return (*both, *(file for file in files if is_list(file) or is_markdown(file)))


def difference(before: Sequence[File], after: Sequence[File], entries: Mapping[str, Entries]) -> Difference:
    """What two own changes, each `plain` beside the other, leave open, with the `entries` of the files they have in
    `common`; with nothing in any part the own change is the same. A name one change holds twice proves nothing."""
    first = {file.name: file for file in before}
    second = {file.name: file for file in after}
    twice = {name for files in (before, after) for name, count in Counter(f.name for f in files).items() if count > 1}
    asked = {file.name: file for file in common(before, after)}
    changed: list[str] = []
    rows: list[str] = []
    moved: list[File] = []
    merged: list[File] = []
    markdown: list[File] = []
    for name in sorted(first.keys() | second.keys()):
        file, found = asked.get(name), entries.get(name)
        if file is None or found is None or name in twice:
            changed.append(name)
            continue
        if data(found) and is_list(file):
            if not same_contents(found):
                rows.append(name)
            continue
        lone = file.status == OPEN
        if not lone and same_modes(found) and same_contents(found):
            old, new = first[name], second[name]
            if same_patch(old, new) or None in (old.patch, new.patch):  # its contents alone say it
                continue
        # the pull request renamed the file, so Git merged the base branch's change into its new name
        gone = name in first and first[name].moved
        if is_markdown(file) and data(found) and not gone and (lone or not same_patch(first[name], file)):
            markdown.append(file)
        elif lone or not regular(found) or not same_modes(found):
            changed.append(name)
        elif same_patch(first[name], file):
            moved.append(file)
        elif file.status == "modified" and None not in (first[name].patch, file.patch):
            merged.append(file)
        else:
            changed.append(name)
    return Difference(tuple(changed), tuple(rows), tuple(moved), tuple(merged), tuple(markdown))


def same_modes(found: Entries) -> bool:
    """Whether a file has the same mode at both heads and at both merge bases."""
    old_base, reviewed, new_base, head = _modes(found)
    return reviewed == head and old_base == new_base


def data(found: Entries) -> bool:
    """Whether a file is a plain data file wherever it is there: no program (`100755`), link or submodule."""
    return all(entry is None or entry[0] == REGULAR for entry in found)


def _modes(found: Entries) -> tuple[str | None, ...]:
    return tuple(None if entry is None else entry[0] for entry in found)


def regular(found: Entries) -> bool:
    """Whether a file is a regular one wherever it is there: no symbolic link (`120000`) and no submodule (`160000`)."""
    return all(entry is None or entry[0].startswith("100") for entry in found)


def same_contents(found: Entries) -> bool:
    """Whether a file has the same content at both heads and at both merge bases, by its blob IDs."""
    old_base, reviewed, new_base, head = (None if entry is None else entry[1] for entry in found)
    return reviewed == head and old_base == new_base
