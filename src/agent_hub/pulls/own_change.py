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
  There the patch also has to be whole: applied to the text at each merge base it makes the blob of the head
  (`certain`).
- **A file without a patch** (binary, a rename, a mode change, too large): the same content by its blob IDs
  (`same_contents`); at the merge bases under its earlier name. GitHub answers a renamed file whose content changed like
  one whose content did not, so a missing patch alone never says that nothing changed.
- **Every file**: the mode at the new head is the merge of both sides (`merged_modes`), also of a list only one of the
  two changes names (`common`); no patch names a mode. What is no regular file, such as a symbolic link, is the same
  only by its content (`regular`): the text GitHub answers for a link is that of the file it names.
- **A file both sides changed near each other**, so that its patch or the place of a hunk is no longer the same: it is
  the same change while the new head holds exactly what a merge without a conflict makes of the reviewed file and the
  base branch's: Git's own merge, followed here line by line (`clean`), or the one every reading of the lines gives
  (`automatic`). A conflict has no such merge, so a resolution by hand is another change, and so is a line added to a
  clean one.
- **A change the base branch made as well**: the new head holds the file as the base branch has it, so only the first of
  the two changes names it. It is no change where both sides hold the same file (`taken`), or where the merge of both
  is the base branch's text (`swallowed`).
- **A renamed file the base branch changed**: Git merges that change into the new name. It is the same rename while the
  new head holds the base branch's content there (`followed`), or the merge of both where the pull request changed the
  content as well.
- **A CSV file** (`is_list`, any path in every repository) is no change, whatever its rows say (ADR-3588): a commit that
  adds, edits or removes one and a conflict in one keep the review. Only a plain data file is free (`data`): one that is
  a program, a link or a submodule at any of the commits is judged as every file.
- **A rename** only one of the two changes names, and every one from or to a CSV file, is read as what Git holds, one
  file removed and one added (`plain`), so neither path is out of sight: a program moved over a Markdown file that was
  in conflict is a removed program.
- **A Markdown file** (`is_markdown`) that is not the same by the rules above is no change while it was in conflict in
  the merge, however the conflict was resolved (ADR-3588): Git's own merge of the two sides, followed here line by line,
  leaves a conflict in it (`conflicted`). Its ending counts in any letter case, as that of a CSV file. It has to be a
  plain data file as well. One edited beside a merge that conflicts elsewhere, or not in conflict in this very merge, is
  another change.
- Everything else, a resolved conflict in any other file included, is another change.

Where the two lists of files prove nothing, because GitHub cuts them, because there are two merge bases or because the
base branch renamed a file, the trees of the same commits decide (`trees`): each entry of the new head is the one of
the only side that changed it, or the file is the merge of both by its texts, a renamed one under its new name
(`renames`). That says the same as the rules above: nothing at the new head was made by hand.
"""

from __future__ import annotations

import hashlib
import re
from collections import Counter
from collections.abc import Callable, Collection, Generator, Iterator, Mapping, Sequence
from dataclasses import dataclass

HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+\d+(?:,\d+)? @@")
MAX_EDITS = 500
"""The lines the base branch may have removed and added in one file for the place of a change in it to be judged; the
time of the comparison grows with the square of them."""
MAX_CHAIN = 64
"""How often a line may stand in a text for Git's histogram comparison to split the text at it."""
MAX_WORK = 5_000_000
"""The steps, each one line looked at or passed, one question about one file may take: whether its patch has one place
(`certain`), whether it is the automatic merge (`automatic`, `clean`), whether Git finds a conflict in it
(`conflicted`)."""
MAX_TOTAL_WORK = 50_000_000
"""The steps all questions of one comparison of two heads may take together, over all its merges and files."""
MAX_LINES = 200_000
"""The lines a text may have to be split into them at all."""
BINARY_BYTES = 8000
"""The bytes at the start of a file in which Git looks for a zero byte, which makes it binary."""
MAX_COST = 256
"""The steps from each end of a part after which Git's classic comparison goes on by estimates."""
Marks = tuple[list[bool], list[bool]]
"""The changed lines of two texts, each with a last False."""
Side = tuple[list[str], list[bool]]
"""A text and its changed lines (`Marks`)."""
Hunk = tuple[int, int, int, int]
"""A change between two texts: its place and its lines in the first one, and both in the second one."""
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
TREE = "40000"
"""The mode of a directory in a tree."""
Tree = Mapping[str, Entry]
"""The entries of a directory by their names."""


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
    change, the files with the same patch whose place is still to be judged (`certain`, else `resolved`), those with
    another patch (`resolved`), and the Markdown files only a conflict explains (`conflicted`)."""

    changed: tuple[str, ...]
    lists: tuple[str, ...]
    moved: tuple[File, ...]
    merged: tuple[File, ...] = ()
    markdown: tuple[File, ...] = ()


def hunks(patch: str) -> tuple[str, ...]:
    """The lines of a patch, each hunk's header without its line numbers and heading."""
    return tuple("@@" if HUNK.match(line) else line for line in patch.split("\n"))


class _Spent(Exception):
    """The steps of a question, or the lines a text may have, ran out: it stays without an answer."""


def budget() -> list[int]:
    """The steps left for one comparison of two heads: one number every question about its files takes from, so the
    whole of it ends, however many merges and files it has."""
    return [MAX_TOTAL_WORK]


def _spend(work: list[int], steps: int) -> None:
    work[0] -= steps
    if work[0] < 0:
        raise _Spent


def _within(total: list[int] | None, question: Callable[[list[int]], bool]) -> bool:
    """The answer of a question that may take `MAX_WORK` steps, but no more than `total` has left, and takes those it
    needed from it; False when they run out, so the file is not proved."""
    total = budget() if total is None else total
    share = max(min(MAX_WORK, total[0]), 0)
    work = [share]
    try:
        return question(work)
    except _Spent:
        return False
    finally:
        total[0] -= share - max(work[0], 0)


def _split(text: str, work: list[int]) -> list[str]:
    """The lines of a text without their line feeds; they are counted before the first one is made."""
    count = text.count("\n") + 1
    if count > MAX_LINES:
        raise _Spent
    _spend(work, count)
    return text.split("\n")


def placed(file: File, old_base: str, new_base: str, total: list[int] | None = None) -> bool:
    """Whether each hunk of the file's patch has the same place in the file's texts at the two merge bases: its
    unchanged and removed lines, together, stand exactly once in both, among lines the base branch left alone
    (`_stays`). `total` is the `budget` of the comparison, here and below; without it the file has one of its own."""
    return _within(total, lambda work: _placed(file, old_base, new_base, work))


def _placed(file: File, old_base: str, new_base: str, work: list[int]) -> bool:
    parts: list[list[str]] = []
    for line in _split(file.patch or "", work):
        if HUNK.match(line):
            parts.append([])
        elif parts and line[:1] in (" ", "-"):
            parts[-1].append(line[1:])
    old, new = _split(old_base, work), _split(new_base, work)
    edits = _edits(old, new, MAX_EDITS, work)
    if not parts or edits is None:
        return False
    counts, counts_now = Counter(old), Counter(new)
    single = {line for line, count in counts.items() if count == counts_now[line] == 1}
    return all(_stays((old, new), part, edits, single, work) for part in parts)


def certain(file: File, old_base: str, new_base: str, found: Entries, total: list[int] | None = None) -> bool:
    """Whether the file's patch, the same at both heads, is the whole change of both: it has one place (`placed`), and
    at that place it makes of the text at each merge base the very blob the head holds. A patch cut anywhere, also
    inside its last line, makes another one."""
    made = ((old_base, found[1]), (new_base, found[3]))
    return _within(
        total,
        lambda work: (
            _placed(file, old_base, new_base, work) and all(_makes(file, text, head, work) for text, head in made)
        ),
    )


def _makes(file: File, base: str, head: Entry | None, work: list[int]) -> bool:
    """Whether the file's patch makes the blob of `head` of the text at a merge base."""
    text = _applied(file.patch or "", base, work)
    if text is None or head is None:
        return False
    data = text.encode("utf-8", "surrogateescape")
    data = b"blob %d\0" % len(data) + data
    digest = hashlib.sha256(data) if len(head[1]) == 64 else hashlib.sha1(data, usedforsecurity=False)
    return digest.hexdigest() == head[1]


def _applied(patch: str, base: str, work: list[int]) -> str | None:
    """A text with a patch applied, each hunk where its unchanged and removed lines stand; None where they do not stand
    exactly once, in the order of the hunks."""
    parts: list[tuple[list[str], list[str]]] = []
    sides: tuple[list[str], ...] = ()
    for line in _split(patch, work):
        if HUNK.match(line):
            parts.append(([], []))
        elif parts and line[:1] == "\\":  # the line before it ends without a line feed
            for side in sides:
                side[-1] = side[-1].removesuffix("\n")
        elif parts and line[:1] in (" ", "-", "+"):
            old, new = parts[-1]
            sides = {" ": (old, new), "-": (old,), "+": (new,)}[line[:1]]
            for side in sides:
                side.append(f"{line[1:]}\n")
    lines = _lines(base, work)
    out: list[str] = []
    at = 0
    for old, new in parts:
        places = _places(lines, old, work)
        if len(places) != 1 or places[0] < at:
            return None
        out += lines[at : places[0]] + new
        at = places[0] + len(old)
    return "".join(out + lines[at:])


def _stays(
    texts: tuple[list[str], list[str]], part: list[str], edits: int, single: Collection[str], work: list[int]
) -> bool:
    """Whether the lines `part` stand once in both texts, at the same place. Two things have to hold, because the base
    branch may have changed the reviewed place while the same lines stand elsewhere:

    - the base branch left the lines around them alone, on each side up to a line of `single`, those that stand only
      once in both texts, or to the end of the file (`_untouched`);
    - every shortest line diff of the two texts, of `edits` lines, leaves them where they are: a diff that matches none
      of them with itself is longer."""
    old, new = texts
    first, second = _places(old, part, work), _places(new, part, work)
    if len(first) != 1 or len(second) != 1:
        return False
    at, now, size = first[0], second[0], len(part)
    return (
        _untouched(texts, (at - 1, now - 1), -1, single, work)
        and _untouched(texts, (at + size, now + size), 1, single, work)
        and _edits(old, new, edits, work, (at, now, size)) is None
    )


def _edits(
    old: list[str], new: list[str], most: int, work: list[int], apart: tuple[int, int, int] = (0, 0, 0)
) -> int | None:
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
            first = line
            kept = range(place, place + size) if diagonal == place - place_now else range(0)
            while (
                line < len(old)
                and line - diagonal < len(new)
                and old[line] == new[line - diagonal]
                and line not in kept
            ):
                line += 1
            _spend(work, 1 + line - first)
            if line >= len(old) and line - diagonal >= len(new):
                return edits
            furthest[diagonal] = line
    return None


def automatic(old_base: str, reviewed: str, new_base: str, head: str, total: list[int] | None = None) -> bool:
    """Whether a file at the new head is the automatic merge of its four contents: of what the reviewed head and the new
    merge base each changed since the old merge base, line by line. As in Git a line both sides left alone has to stand
    between two changes; here it has to be a line nobody can mistake, one that is not blank and stands only once in all
    three texts. Lines that repeat can be matched in more than one way, so the merge has to come out the same with every
    pair of the first and the last shortest diff of each side. False for a conflict, for a side with more than
    `MAX_EDITS` changed lines and for a file that is empty anywhere."""
    texts = (old_base, reviewed, new_base, head)
    return all(texts) and _within(total, lambda work: _automatic(texts, work))


def _automatic(texts: tuple[str, str, str, str], work: list[int]) -> bool:
    old, own, new, found = (_lines(text, work) for text in texts)
    mine, theirs = _matches(old, own, work), _matches(old, new, work)
    if not mine or not theirs:
        return False
    single = [Counter(text) for text in (old, own, new)]
    sure = {line for line in single[0] if line.strip() and all(count[line] == 1 for count in single)}
    return all(_merge(old, (own, new), (one, two), sure, work) == found for one in mine for two in theirs)


def conflicted(
    old_base: str | None, reviewed: str | None, new_base: str | None, total: list[int] | None = None
) -> bool:
    """Whether a merge of the new merge base into the reviewed head conflicts in a file, from its texts there and at the
    old merge base, None where it is absent: one side removed the file the other changed, or Git's own merge of the
    texts leaves a conflict. That merge is followed step by step as Git does it by default (`_histogram`, `_hunks`,
    `_joined`), so blank and repeated lines are matched as Git matches them. Where the versions of Git differ
    (`_slide`), both ways have to conflict. False where that is not told: over `MAX_WORK` or `MAX_COST`. A repository
    can name another merge for a file in its `.gitattributes`: ask `merged_by_default` as well."""
    if reviewed in (old_base, new_base) or new_base == old_base:
        return False
    if reviewed is None or new_base is None:
        return True
    texts = (old_base or "", reviewed, new_base)
    if any("\0" in text[:BINARY_BYTES] and b"\0" in text[:BINARY_BYTES].encode()[:BINARY_BYTES] for text in texts):
        return True  # Git merges no binary file
    return _within(total, lambda work: all(merge is None for merge in _merges(texts, work)))


def clean(old_base: str, reviewed: str, new_base: str, head: str, total: list[int] | None = None) -> bool:
    """Whether a file at the new head is exactly what Git's own merge of the new merge base into the reviewed head makes
    of the texts, without a conflict (`_merges`): such a text holds nothing made by hand, whatever lines repeat in it
    and however much the base branch changed. Where the versions of Git differ, the result of either one counts. False
    for a conflict, for a file Git calls binary and where the merge is not told, as in `conflicted`."""
    texts = (old_base, reviewed, new_base)
    if any("\0" in text for text in texts):
        return False
    return _within(total, lambda work: any(merge == head for merge in _merges(texts, work)))


def _merges(texts: tuple[str, str, str], work: list[int]) -> Iterator[str | None]:
    """What Git's merge makes of a text both sides changed, by the older and by the newer versions of Git (`_slide`),
    None for a conflict. Raises `_Spent` where it is not told."""
    old, own, new = (_lines(text, work) for text in texts)
    marks, marks_new = _histogram(old, own, work), _histogram(old, new, work)
    if marks is None or marks_new is None:
        raise _Spent
    for again in (False, True):
        _spend(work, 2 * len(old) + len(own) + len(new))  # the lines `_hunks` and `_joined` pass
        mine, theirs = _hunks(old, own, marks, again, work), _hunks(old, new, marks_new, again, work)
        if mine is None or theirs is None:
            raise _Spent
        yield _joined((own, new), (mine, theirs), len(old))


def both_hold(found: Entries) -> bool:
    """Whether the reviewed head and the new merge base both hold a file, so its conflict is one of their texts; where
    one of them removed it no attribute settles the conflict."""
    return found[1] is not None and found[2] is not None


def attribute_files(file: File) -> tuple[str, ...]:
    """The files in which a repository may name how Git merges a file: `.gitattributes` in its directory and in each
    one above it, for its earlier name as well."""
    found: dict[str, None] = {}
    for name in (file.name, file.base_name):
        parts = name.split("/")[:-1]
        found |= {"/".join((*parts[:depth], ".gitattributes")): None for depth in range(len(parts) + 1)}
    return tuple(found)


def merged_by_default(file: File, texts: Collection[str], total: list[int] | None = None) -> bool:
    """Whether none of the texts of a file's `attribute_files` can name another merge for it than Git's default one, as
    `*.md merge=union` does, with which Git merges what `conflicted` calls a conflict. Any word on `merge` counts,
    whatever it says, and so do `binary` and every name the texts define themselves (`[attr]`), which can set it. A
    pattern is left out only where the file cannot match it: the text behind its last wildcard does not end the name."""
    return _within(total, lambda work: _merged_by_default(file, texts, work))


def _merged_by_default(file: File, texts: Collection[str], work: list[int]) -> bool:
    lines = [
        re.split(r"[ \t\r]+", line.strip(" \t\r")) for text in texts for line in _split(text.lstrip("\ufeff"), work)
    ]
    ends = tuple(name.lower() for name in (file.name, file.base_name))
    names = {"merge", "binary"} | {line[0].removeprefix("[attr]") for line in lines if line[0].startswith("[attr]")}
    for pattern, *words in lines:
        if pattern.startswith("#") or names.isdisjoint(word.lstrip("-!").split("=", 1)[0] for word in words):
            continue
        end = re.split(r"[*?\[\]\\]", pattern)[-1].removeprefix("/").lower()
        if pattern.startswith(('"', "[attr]")) or any(name.endswith(end) for name in ends):
            return False
    return True


def resolved(file: File, texts: Sequence[str | None], found: Entries, total: list[int] | None = None) -> str | None:
    """What proves that a file both sides changed is no change of the pull request's own, from its four texts and
    entries (under its earlier name at the merge bases): `AUTOMATIC`, the automatic merge of both, as Git makes it
    (`clean`) or by the lines nobody can mistake (`automatic`), or `CONFLICT`, a Markdown file that is a plain data
    file and was in conflict by Git's default merge; None when none does. The caller asks `merged_by_default` too where
    both sides hold the file (`both_hold`)."""
    old_base, reviewed, new_base, head = texts
    if old_base is not None and reviewed is not None and new_base is not None and head is not None:
        if clean(old_base, reviewed, new_base, head, total):
            return AUTOMATIC
        if file.previous is None and automatic(old_base, reviewed, new_base, head, total):
            return AUTOMATIC
    return CONFLICT if is_markdown(file) and data(found) and conflicted(old_base, reviewed, new_base, total) else None


def _joined(sides: tuple[list[str], list[str]], hunks: tuple[list[Hunk], list[Hunk]], size: int) -> str | None:
    """Git's merge of the changes of two sides of a text of `size` lines, None for a conflict. Changes that touch or
    overlap conflict unless they are the same one. Then a change is joined to the one before it when nothing stands
    between them on either side, and a joined part of two kinds is a conflict too, unless both sides hold the same.
    The merge is the text of the first side with each part only the second side changed in its place."""
    (own, new), (mine, theirs) = sides, hunks
    parts: list[tuple[int, Hunk]] = []  # 0 for a conflict, else the side; the place and the size on each side

    def join(kind: int, at: int, count: int, at_new: int, count_new: int) -> None:
        if parts:
            before, (first, lines, first_new, lines_new) = parts[-1]
            if at <= first + lines or at_new <= first_new + lines_new:
                whole = (first, at + count - first, first_new, at_new + count_new - first_new)
                parts[-1] = (before if before == kind else 0, whole)
                return
        parts.append((kind, (at, count, at_new, count_new)))

    one = two = 0
    while one < len(mine) or two < len(theirs):
        # behind the last change of a side its lines stand as far from the old ones as its whole text is longer
        at, gone, to, come = mine[one] if one < len(mine) else (size, 0, len(own), 0)
        at_new, gone_new, to_new, come_new = theirs[two] if two < len(theirs) else (size, 0, len(new), 0)
        if two == len(theirs) or (one < len(mine) and at + gone < at_new):
            join(1, to, come, to_new - at_new + at, gone)
            one += 1
        elif one == len(mine) or at_new + gone_new < at:
            join(2, to - at + at_new, gone_new, to_new, come_new)
            two += 1
        else:
            if (at, gone, own[to : to + come]) != (at_new, gone_new, new[to_new : to_new + come_new]):
                start, end = min(at, at_new), max(at + gone, at_new + gone_new)
                first, first_new = to - at + start, to_new - at_new + start
                last, last_new = to + come + end - at - gone, to_new + come_new + end - at_new - gone_new
                join(0, first, last - first, first_new, last_new - first_new)
            one, two = one + (at + gone <= at_new + gone_new), two + (at_new + gone_new <= at + gone)
    out: list[str] = []
    done = 0
    for kind, (at, count, at_new, count_new) in parts:
        theirs_there = new[at_new : at_new + count_new]
        if kind == 0 and (not count or not count_new or own[at : at + count] != theirs_there):
            return None
        if kind == 2:
            out += own[done:at] + theirs_there
            done = at + count
    return "".join(out + own[done:])


def _hunks(old: list[str], new: list[str], marks: Marks, again: bool, work: list[int]) -> list[Hunk] | None:
    """The changes between two texts as Git's merge sees them, from the lines `_histogram` marked, which stay as they
    are; None where `_slide` does not tell."""
    gone, come = list(marks[0]), list(marks[1])
    sides = (old, gone), (new, come)
    if not all(_slide(one, other, again, work) for one, other in (sides, sides[::-1])):
        return None
    found: list[Hunk] = []
    at = at_new = 0
    while at < len(old) or at_new < len(new):
        start, start_new = at, at_new
        while gone[at]:
            at += 1
        while come[at_new]:
            at_new += 1
        if (at, at_new) == (start, start_new):
            at, at_new = at + 1, at_new + 1
        else:
            found.append((start, at - start, start_new, at_new - start_new))
    return found


def _histogram(old: list[str], new: list[str], work: list[int]) -> Marks | None:
    """The removed lines of `old` and the added ones of `new` by Git's histogram comparison: the common run with the
    rarest line, the longest of these, splits both texts, and so does the next one in each part. A part whose common
    lines all stand more than `MAX_CHAIN` times in it goes to the classic comparison (`_classic`). None when `work`, the
    lines still to be looked at, runs out."""
    gone, come = [False] * (len(old) + 1), [False] * (len(new) + 1)
    parts = [(0, len(old), 0, len(new))]
    while parts:
        start, end, start_new, end_new = parts.pop()
        found = None
        if start < end and start_new < end_new:
            common, found = _rarest(old, new, (start, end, start_new, end_new), work)
            if work[0] < 0:
                return None
            if common and found is None:
                marks = _classic(old[start:end], new[start_new:end_new], work)
                if marks is None:
                    return None
                gone[start:end], come[start_new:end_new] = marks[0][:-1], marks[1][:-1]
                continue
        if found is None:
            gone[start:end] = [True] * (end - start)
            come[start_new:end_new] = [True] * (end_new - start_new)
            continue
        at, at_new, size = found
        parts += [(start, at, start_new, at_new), (at + size, end, at_new + size, end_new)]
    return gone, come


def _rarest(
    old: list[str], new: list[str], part: tuple[int, int, int, int], work: list[int]
) -> tuple[bool, tuple[int, int, int] | None]:
    """Whether a part of two texts has a line in common, and its run that splits it (`_histogram`): the place in both
    texts and its number of lines, None when each stands more than `MAX_CHAIN` times in the part of `old`."""
    start, end, start_new, end_new = part
    places: dict[str, list[int]] = {}
    for at in range(start, end):
        places.setdefault(old[at], []).append(at)
    work[0] -= end - start + end_new - start_new
    common, found = False, (0, 0, 0)
    least = MAX_CHAIN + 1
    line = start_new
    while line < end_new and work[0] >= 0:
        here, after = places.get(new[line], []), line + 1
        common = common or bool(here)
        behind = start
        for at in here if len(here) <= least else ():
            if at < behind:  # in the run just seen
                continue
            first, last, rare = at, at + 1, len(here)
            shift = line - at
            while first > start and first + shift > start_new and old[first - 1] == new[first - 1 + shift]:
                first -= 1
                rare = min(rare, len(places[old[first]]))
            while last < end and last + shift < end_new and old[last] == new[last + shift]:
                rare = min(rare, len(places[old[last]]))
                last += 1
            work[0] -= last - first
            behind, after = last, max(after, last + shift)
            if last - first > max(found[2], 1) or rare < least:
                found, least = (first, first + shift, last - first), rare
        line = after
    return common, found if least <= MAX_CHAIN else None


class _Group:
    """A group of changed lines of a text, from `start` to `end`, empty before an unchanged line, and the group of the
    other text that belongs to it, which ends at `beside`. In both `marks`, True for a changed line, the last False also
    stands before the first line. Every line passed counts in `work`; once it runs out no group moves any more."""

    def __init__(self, text: list[str], marks: list[bool], other: list[bool], work: list[int]) -> None:
        self.text, self.marks, self.other, self.work = text, marks, other, work
        self.start = self.end = self.beside = 0
        self._widen()

    def _widen(self) -> None:
        end, beside = self.end, self.beside
        while self.marks[self.end]:
            self.end += 1
        while self.other[self.beside]:
            self.beside += 1
        self.work[0] -= 1 + self.end - end + self.beside - beside

    def next(self) -> None:
        self.start = self.end = self.end + 1
        self.beside += 1
        self._widen()

    def paired(self) -> bool:
        """Whether the other text has changed lines there."""
        return self.other[self.beside - 1]

    def first_beside(self) -> int:
        """The start of the other text's group."""
        first = self.beside
        while self.other[first - 1]:
            first -= 1
        self.work[0] -= 1 + self.beside - first
        return first

    def up(self) -> bool:
        """Moves the group one line up, joined with one it meets, where the lines allow it."""
        if self.work[0] < 0 or not self.start or self.text[self.start - 1] != self.text[self.end - 1]:
            return False
        self.start, self.end = self.start - 1, self.end - 1
        self.marks[self.start], self.marks[self.end] = True, False
        while self.marks[self.start - 1]:
            self.start -= 1
            self.work[0] -= 1
        self.beside = self.first_beside() - 1
        return True

    def down(self) -> bool:
        """Moves the group one line down, joined with one it meets, where the lines allow it."""
        if self.work[0] < 0 or self.end == len(self.text) or self.text[self.start] != self.text[self.end]:
            return False
        self.marks[self.start], self.marks[self.end] = False, True
        self.start, self.end = self.start + 1, self.end + 1
        self.beside += 1
        self._widen()
        return True

    def settle(self) -> None:
        """Moves the group as far up and then as far down as it goes, until it meets no other one, and back up to the
        last place beside a change of the other text, if there is one."""
        lines = 0
        while lines != self.end - self.start:
            lines = self.end - self.start
            while self.up():
                pass
            paired = self.paired()
            while self.down():
                paired = paired or self.paired()
        while paired and not self.paired() and self.up():
            pass


def _slide(side: Side, opposite: Side, again: bool, work: list[int]) -> bool:
    """Moves each group of changed lines of a text as Git does where the lines around it repeat (`_Group.settle`); the
    `opposite` side is the other text. Newer versions of Git then compare a moved group `again` with the change
    beside it, because the two may have lines in common now, and older ones do not. False when `work` runs out or
    `_classic` does not tell."""
    (text, marks), (beyond, other) = side, opposite
    group = _Group(text, marks, other, work)
    while work[0] >= 0:
        was = group.start, group.end
        if group.start < group.end:
            group.settle()
        if again and (group.start, group.end) != was and group.paired():
            first = group.first_beside()
            found = _classic(text[group.start : group.end], beyond[first : group.beside], work)
            if found is None:
                return False
            marks[group.start : group.end], other[first : group.beside] = found[0][:-1], found[1][:-1]
        if group.end == len(text):
            return work[0] >= 0
        group.next()
    return False


def _classic(old: list[str], new: list[str], work: list[int]) -> Marks | None:
    """The removed and the added lines by Git's classic comparison, a shortest diff but for the lines set aside first
    (`_kept`); None when it costs more than `MAX_COST` or `work`, where Git goes on by estimates."""
    gone, come = [False] * (len(old) + 1), [False] * (len(new) + 1)
    start = 0
    while start < min(len(old), len(new)) and old[start] == new[start]:
        start += 1
    end = 0
    while end < min(len(old), len(new)) - start and old[-1 - end] == new[-1 - end]:
        end += 1
    work[0] -= len(old) + len(new)
    if work[0] < 0:
        return None
    mine, theirs = _kept((old, gone), new, start, end, work), _kept((new, come), old, start, end, work)
    if work[0] < 0:
        return None
    one, two = [old[at] for at in mine], [new[at] for at in theirs]
    parts = [(0, len(one), 0, len(two))]
    while parts:
        first, last, first_new, last_new = parts.pop()
        while first < last and first_new < last_new and one[first] == two[first_new]:
            first, first_new = first + 1, first_new + 1
        while first < last and first_new < last_new and one[last - 1] == two[last_new - 1]:
            last, last_new = last - 1, last_new - 1
        if first == last or first_new == last_new:
            for at in mine[first:last]:
                gone[at] = True
            for at in theirs[first_new:last_new]:
                come[at] = True
            continue
        middle = _middle(one, two, (first, last, first_new, last_new), work)
        if middle is None:
            return None
        parts += [(first, middle[0], first_new, middle[1]), (middle[0], last, middle[1], last_new)]
    return gone, come


def _kept(side: Side, other: list[str], start: int, end: int, work: list[int]) -> list[int]:
    """The lines of a text the classic comparison looks at, without the `start` and `end` lines both texts begin and end
    with. It marks the others as changed first: those the other text does not have, and those it has often that stand
    among many such ones. It stops once `work` runs out."""
    text, marks = side
    counts = Counter(other)
    often = 1
    size = len(text)
    while size:
        size, often = size >> 2, often << 1
    often = min(often, 1024)
    last = len(text) - end
    kinds = [min(counts[line], 1) + (counts[line] >= often) for line in text]  # 0 for none, 2 for often
    found: list[int] = []
    for at in range(start, last):
        if work[0] < 0:
            break
        if kinds[at] == 1 or (kinds[at] == 2 and not _aside(kinds, at, start, last, work)):
            found.append(at)
        else:
            marks[at] = True
    return found


def _aside(kinds: list[int], at: int, start: int, end: int, work: list[int]) -> bool:
    """Whether a line the other text has often stands among lines it does not have, on both sides (`_kept`)."""
    none, often = 0, 2
    for way in (range(at - 1, max(start, at - 100) - 1, -1), range(at + 1, min(end, at + 101))):
        before = none
        for place in way:
            work[0] -= 1
            if kinds[place] == 1:
                break
            none, often = none + (kinds[place] == 0), often + (kinds[place] == 2)
        if none == before:
            return False
    return often * 4 < often + none


def _middle(old: list[str], new: list[str], part: tuple[int, int, int, int], work: list[int]) -> tuple[int, int] | None:
    """Where the paths of a shortest diff from both ends of a part meet, as in Git (Myers, in linear space)."""
    start, end, start_new, end_new = part
    ahead, back = {start - start_new: start}, {end - end_new: end}
    low, high = start - end_new, end - start_new
    odd = (end - end_new - start + start_new) % 2 == 1
    far = end + end_new + 1
    reach = [start - start_new] * 2, [end - end_new] * 2  # the lowest and the highest diagonal of both ways
    for _ in range(MAX_COST - 1):
        for forward, (found, met) in ((True, (ahead, back)), (False, (back, ahead))):
            ends, edge = reach[not forward], -1 if forward else far
            for side, (limit, step) in enumerate(((low, -1), (high, 1))):
                if ends[side] == limit:
                    ends[side] -= step
                else:
                    ends[side] += step
                    found[ends[side] + step] = edge
            other = reach[forward]
            for diagonal in range(ends[1], ends[0] - 1, -2):
                below, above = found[diagonal - 1], found[diagonal + 1]
                if forward:
                    line = first = below + 1 if below >= above else above
                    while line < end and line - diagonal < end_new and old[line] == new[line - diagonal]:
                        line += 1
                else:
                    line = first = below if below < above else above - 1
                    while line > start and line - diagonal > start_new and old[line - 1] == new[line - 1 - diagonal]:
                        line -= 1
                work[0] -= 1 + abs(line - first)
                found[diagonal] = line
                if (
                    odd is forward
                    and other[0] <= diagonal <= other[1]
                    and (met[diagonal] <= line if forward else line <= met[diagonal])
                ):
                    return line, line - diagonal
            if work[0] < 0:
                return None
    return None


def _lines(text: str, work: list[int]) -> list[str]:
    """The lines of a text with their line feeds, so a last line without one is another line (`_split`)."""
    *lines, last = _split(text, work)
    return [f"{line}\n" for line in lines] + ([last] if last else [])


def _matches(old: list[str], new: list[str], work: list[int]) -> list[list[int]]:
    """For each line of `old` its place in `new`, -1 for none, by a shortest diff read from the start and by one read
    from the end; none for more than `MAX_EDITS` lines."""
    first, last = _matched(old, new, work), _matched(old[::-1], new[::-1], work)
    if first is None or last is None:
        return []
    return [first, [-1 if at < 0 else len(new) - 1 - at for at in reversed(last)]]


def _matched(old: list[str], new: list[str], work: list[int]) -> list[int] | None:
    """The places of the lines of `old` in `new` by Myers' greedy algorithm, None for more than `MAX_EDITS` lines."""
    furthest = {1: 0}
    steps: list[dict[int, int]] = []
    for edits in range(MAX_EDITS + 1):
        _spend(work, len(furthest))
        steps.append(dict(furthest))
        for diagonal in range(-edits, edits + 1, 2):
            line = first = _start(furthest, edits, diagonal)
            while line < len(old) and line - diagonal < len(new) and old[line] == new[line - diagonal]:
                line += 1
            _spend(work, 1 + line - first)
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
    old: list[str],
    sides: tuple[list[str], list[str]],
    places: tuple[list[int], list[int]],
    sure: Collection[str],
    work: list[int],
) -> list[str] | None:
    """The merge of two sides by the places of the lines of `old` in them, None for a conflict (`automatic`)."""
    (own, new), (mine, theirs) = sides, places
    _spend(work, len(old) + len(own) + len(new))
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


def _untouched(
    texts: tuple[list[str], list[str]], places: tuple[int, int], step: int, single: Collection[str], work: list[int]
) -> bool:
    """Whether two texts, read from a place in each up (`step` -1) or down (1), are the same up to a line of `single` or
    to the end of both."""
    (old, new), (at, now) = texts, places
    while 0 <= at < len(old) and 0 <= now < len(new):
        _spend(work, 1)
        if old[at] != new[now]:
            return False
        if old[at] in single:
            return True
        at, now = at + step, now + step
    return not 0 <= at < len(old) and not 0 <= now < len(new)


def _places(text: list[str], part: list[str], work: list[int]) -> list[int]:
    """Where the lines `part` stand together in `text`; none for no lines."""
    if not part:
        return []
    starts = max(len(text) - len(part) + 1, 0)
    _spend(work, starts)
    found: list[int] = []
    for at in range(starts):
        if text[at] == part[0]:
            _spend(work, len(part))
            if text[at : at + len(part)] == part:
                found.append(at)
    return found


def _csv(name: str) -> bool:
    return name.lower().endswith(".csv")


def _markdown(name: str) -> bool:
    return name.lower().endswith(".md")


def is_list(file: File) -> bool:
    """Whether a file is a CSV file and was no other kind of file before."""
    return _csv(file.name) and _csv(file.base_name)


def is_markdown(file: File) -> bool:
    """Whether a file is a Markdown file and was no other kind of file before."""
    return _markdown(file.name) and _markdown(file.base_name)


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
    status and earlier name, as the later one names them, and every other one as `OPEN`, because the base branch may
    have brought all of it. A file of an added or removed status is absent at the merge bases or at the heads."""
    first, second = {file.name: file for file in before}, {file.name: file for file in after}
    both = [file for file in after if file.name in first and _alike(first[file.name], file)]
    names = {file.name for file in both}
    lone = [name for name in {**first, **second} if name not in names]
    return (*both, *(File(name, OPEN) for name in lone))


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
    parts = {"moved": moved, "merged": merged, "markdown": markdown}
    for name in sorted(first.keys() | second.keys()):
        file, found = asked.get(name), entries.get(name)
        if file is None or found is None or name in twice:
            changed.append(name)
            continue
        if data(found) and is_list(file):
            if not same_contents(found):
                rows.append(name)
            continue
        old, new = first.get(name), second.get(name)
        if file.status == OPEN or old is None or new is None:
            part = _of_one(file, found, old, new)
        else:
            part = _of_both(old, new, found)
        if part == "changed":
            changed.append(name)
        elif part != "same":
            parts[part].append(file)
    return Difference(tuple(changed), tuple(rows), tuple(moved), tuple(merged), tuple(markdown))


def _of_one(file: File, found: Entries, old: File | None, new: File | None) -> str:
    """The part of a `Difference` a file belongs to that only one change names, or both in another way; `same` for
    none of them."""
    if old is not None and old.moved:
        # the pull request renamed the file, so Git merged the base branch's change into its new name
        return "changed"
    if taken(found):
        return "same"
    if is_markdown(file) and data(found):
        return "markdown"
    left = new is None and regular(found) and merged_modes(found) and swallowed(found)
    return "merged" if left else "changed"


def _of_both(old: File, new: File, found: Entries) -> str:
    """The part of a `Difference` a file belongs to that both changes name in the same way; `same` for none of them."""
    alike, patches = same_patch(old, new), None not in (old.patch, new.patch)
    if same_modes(found) and same_contents(found) and (alike or not patches):  # its contents alone say it
        return "same"
    if is_markdown(new) and data(found) and not old.moved and not alike:
        return "markdown"
    if not regular(found) or not merged_modes(found):
        return "changed"
    if old.patch is new.patch is None and followed(found):  # its contents alone say it
        return "same"
    other = "merged" if patches and new.status in ("modified", "renamed") else "changed"
    return "moved" if alike else other


def same_modes(found: Entries) -> bool:
    """Whether a file has the same mode at both heads and at both merge bases."""
    old_base, reviewed, new_base, head = _modes(found)
    return reviewed == head and old_base == new_base


def merged_modes(found: Entries) -> bool:
    """Whether the mode of a file at the new head is the merge of both sides: the one only one of them changed, or the
    one both hold."""
    old_base, reviewed, new_base, head = _modes(found)
    if reviewed == old_base:
        return head == new_base
    return head == reviewed and new_base in (old_base, reviewed)


def taken(found: Entries) -> bool:
    """Whether both sides made the same change of a file and the new head holds it: nothing of it is the pull request's
    own any more, and nothing else was made of it."""
    old_base, reviewed, new_base, head = found
    return reviewed == new_base == head != old_base


def swallowed(found: Entries) -> bool:
    """Whether both sides changed a file that is there at every commit, and the new head holds it as the base branch
    has it: the base branch may have made the same change and more, which only the merge of the texts says."""
    old_base, _reviewed, new_base, head = found
    return None not in found and head == new_base != old_base


def followed(found: Entries) -> bool:
    """Whether the pull request left the content of a file alone, as a rename does, and the new head holds the one the
    base branch gave it."""
    if None in found:
        return False
    old_base, reviewed, new_base, head = (None if entry is None else entry[1] for entry in found)
    return reviewed == old_base and head == new_base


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


@dataclass(frozen=True)
class Open:
    """A file both sides changed, whose texts decide (`trees`): `entries` are the four Git merged, whatever name each of
    them had; `file` has its name at the new head, and its earlier one where a side renamed it (`renames`)."""

    file: File
    entries: Entries


@dataclass(frozen=True)
class Left:
    """What the trees of a merge leave open (`trees`): the CSV files that are no merge of both sides, which is no
    change; the files whose texts decide; each file one side changed while the other no longer has it (`gone`), which
    that side may have renamed to one that is new and holds more at the new head than it gave it (`came`)."""

    lists: tuple[str, ...] = ()
    files: tuple[Open, ...] = ()
    gone: tuple[Open, ...] = ()
    came: tuple[Open, ...] = ()


def trees(
    olds: Sequence[str], reviewed: str, new_base: str, head: str, *, strict: bool = False
) -> Generator[set[str], Mapping[str, Tree], Left | None]:
    """Whether the tree of the new head is the merge of that of the new merge base into that of the reviewed head, read
    from the directories alone: it asks for trees by their IDs and is sent their entries, level by level, and only for
    the directories whose IDs do not say it. So neither the number of changed files nor a missing patch matters. `olds`
    is the tree of the merge base, or with two merge bases theirs and that of their own one, because Git merges those
    first (`_merged_base`). Returns what the texts have to decide, None where an entry is neither side's and no text
    can say why. `strict` takes a CSV file for what every other file is."""
    level: list[tuple[str, tuple[Entry | None, ...]]] = [
        ("", tuple((TREE, tree) for tree in (*olds, reviewed, new_base, head)))
    ]
    lists: list[str] = []
    files: list[Open] = []
    gone: list[Open] = []
    came: list[Open] = []
    while level:
        held = yield {entry[1] for _place, found in level for entry in found if entry is not None}
        below: list[tuple[str, tuple[Entry | None, ...]]] = []
        for place, found in level:
            sides = [{} if entry is None else held[entry[1]] for entry in found]
            for name in sorted({name for side in sides for name in side}):
                entries = tuple(side.get(name) for side in sides)
                if _one_side(entries):
                    continue
                if all(entry is None or entry[0] == TREE for entry in entries):
                    below.append((f"{place}{name}/", entries))
                    continue
                file = File(f"{place}{name}", OPEN)
                if not strict and is_list(file) and data(entries):
                    lists.append(file.name)
                    continue
                known, old = _merged_base(entries[:-3])
                if not known or not regular(entries):
                    return None
                part = _part((old, *entries[-3:]))
                {"gone": gone, "came": came, "files": files}[part].append(Open(file, (old, *entries[-3:])))
        level = below
    return Left(tuple(lists), tuple(files), tuple(gone), tuple(came))


def _part(found: Entries) -> str:
    """The part of a `Left` a file belongs to that is no side's alone."""
    old_base, reviewed, new_base, head = found
    if (reviewed is None) == (new_base is None):
        return "files"
    if old_base is not None and head is None:
        return "gone"
    return "came" if old_base is None and head is not None else "files"


def _one_side(entries: tuple[Entry | None, ...]) -> bool:
    """Whether the new head holds what Git takes without a look into the file or directory: what both sides hold, or
    what the only side that changed it made of it."""
    reviewed, new_base, head = entries[-3:]
    if reviewed == new_base:
        return head == reviewed
    known, old = _merged_base(entries[:-3])
    if not known or old not in (reviewed, new_base):
        return False
    return head == (new_base if old == reviewed else reviewed)


def _merged_base(olds: tuple[Entry | None, ...]) -> tuple[bool, Entry | None]:
    """The entry at the merge base, or at the merge of the two merge bases (`trees`); False where only the merge of
    their texts would say it."""
    if len(olds) == 1:
        return True, olds[0]
    first, second, common = olds
    if second in (first, common):
        return True, first
    return first == common, second


def renames(lost: Open, came: Sequence[Open]) -> list[Open]:
    """Each file of `came` the side that no longer has the file `lost` may have renamed it to, with the four entries Git
    merges then; those that kept the name of the file first. Whether one of them is the rename the texts alone say: the
    new head has to hold the merge of these entries."""
    by_pull = lost.entries[1] is None
    old, reviewed, new_base, _head = lost.entries
    found: list[Open] = []
    for item in sorted(came, key=lambda item: _last(item.file.name) != _last(lost.file.name)):
        if by_pull == (item.entries[2] is None):
            sides = (item.entries[1], new_base) if by_pull else (reviewed, item.entries[2])
            file = File(item.file.name, "renamed", lost.file.name)
            found.append(Open(file, (old, *sides, item.entries[3])))
    return found


def _last(name: str) -> str:
    return name.rpartition("/")[2]
