"""The rows a measuring run renewed, carried into the lists of the newest head of develop (ADR-2852).

A run measures one commit, and develop moves on while it does. The VM that entered the results reports each line of a
list it changed, as it was and as it is. A row whose columns of the run (`_run`) are others on develop by now was
renewed there and keeps its line, so the commit never takes back a result of develop and never has a conflict in a list.
A line that differs in anything else, as after new columns of the list, gets the new values of the run alone (`_onto`).
Its maximum may then be another one than the values were judged by. What the line says and what the VM found are held
against the one it gets, and it enters only when both are within it or both are over it (`_line`, `Change.judged`).
The header is no row: no change replaces it, also not one of a row named like its first column.
In a list with entries beside it (ADR-3245) the file may have no line for a row because only an entry names it. Such a
row comes with one that never ran as it was, and gets its line at its place. If develop removed the row meanwhile, an
entry says so and keeps it gone, whatever line the file has; the hub knows it from its last reading (`Ignored.left`).
A list without entries has a line for every row, so there the row has left the list.
A row that left it is named as such and not as a newer one (`Carried.gone`).
A line of develop that is not one readable record may be the line of any row whose name stands in it. Such a row gets no
second one, and it is no newer one either: somebody has to repair the line (`Carried.unreadable`). Below a header that
is none of the list (`lists.header`) nothing is entered at all, because nobody can say which columns a line needs there.
No line enters with an ignore its row does not have on develop (`_line`). Without entries the line there says it. With
them only the whole list does, because an entry may have taken back what the line still says; the hub knows that list
from its last reading, and where develop's files are others by now, no line enters with an ignore at all: such a row is
named with that reason (`Carried.moved`).
An ignore ends with the failure it was given for. One of a response time that is within its maximum by now goes to no
later overrun (`rules.has_left`). And a good run the file alone holds has ended what an older entry still says, and it
stays ended: a bad run that takes the place of its line says the time of its own run in the column of the ignore
(`_ending`), or the end of the measuring run by the hub's own clock when that is earlier (`rules.at_most`): so always a
time that has come, whatever clock the VM had. It holds nothing and stands for the newer run.
A line ends with LF or CRLF. Neither is a part of it, and a list keeps the line ends it has.
The lines are content of the repository's scripts, taken over as they are.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime

from agent_hub.measuring.rules import DEFAULT_MAXIMUM, at_most, good, has_left, limit
from agent_hub.measuring.rules import ignored as holds
from agent_hub.measuring.store import Change
from agent_hub.pulls import lists
from agent_hub.pulls.lists import FORMS, TIMES

_MAXIMUM = re.compile(r"[1-9][0-9]{0,8}")
EVER = datetime.max.replace(tzinfo=UTC)
"""The end of an ignore that lets every other one in: whether the ignore of a line alone keeps it out (`carry`)."""
_APART = re.compile(r'[\s"\x00-\x1f\x7f-\x9f]+')
"""What a name is compared without in a line nobody can read: quotes, spaces and control characters."""


@dataclass(frozen=True)
class Ignored:
    """The ends of the ignores the rows of a list of develop have with its entries, by the row's name, as the hub read
    the files with this mark (`lists.mark`). A row without one, with one nobody can read, or with one of an overrun it
    has left (`rules.has_left`) is not in it. `left` are the rows that are no longer in the list by these files."""

    mark: str | None
    until: Mapping[str, datetime]
    left: frozenset[str] = frozenset()


@dataclass(frozen=True)
class Carried:
    """The text of the list with the changes, the entries whose run is another one by now, the changes the list does
    not take (`_line`), those of a row whose only line on develop, or the header above it, nobody can read, those of a
    row that is no longer in the list, and those whose ignore alone keeps them out, because the hub has not read
    develop's files of now: these rows stay as they were. `entered` are the others, each with the line the list got."""

    text: str
    newer: tuple[str, ...]
    refused: tuple[Change, ...] = ()
    unreadable: tuple[Change, ...] = ()
    gone: tuple[Change, ...] = ()
    moved: tuple[Change, ...] = ()
    entered: tuple[Change, ...] = ()


def carry(
    text: str,
    changes: Iterable[Change],
    *,
    entries: bool,
    ended: datetime,
    ignored: Mapping[str, datetime] | None = None,
    left: Collection[str] = (),
) -> Carried:
    """The list with the changes; `entries`: whether it has entries beside it (module docstring), `ended` the end of the
    measuring run by the hub's own clock, and `ignored` the ends of the ignores its rows have with the entries
    (`Ignored.until`), None where the hub does not know them. `left` are the rows an entry took out of the list
    (`Ignored.left`)."""
    lines = text.split("\n")
    plain = _plain(lines)
    places = {line: at for at, line in enumerate(plain) if at}  # the header is no row
    named, odd = _read(plain)
    newer: list[str] = []
    refused, moved, unreadable, gone = (list[Change]() for _kind in range(4))
    entered: list[tuple[int | None, Change]] = []
    for change in changes:
        header, at = lists.header(change.list, plain[0]), places.get(change.was)
        if at is None:
            at = _standing(plain, named.get(change.entry, ()), change)
        held = None if at is None else plain[at]
        until = (ignored or {}).get(change.entry) if entries else _until(change.list, held)
        if header is None or (at is None and change.entry not in named and _in(odd, change.entry)):
            unreadable.append(change)
        elif entries and change.entry in left:
            gone.append(change)
        elif at is None and change.entry in named:
            newer.append(change.entry)
        elif at is None and not (entries and _never(change.was)):
            gone.append(change)
        elif held is not None and held != change.was and not _formed(change.list, held, len(header)):
            unreadable.append(change)
        elif (line := _line(held, change, len(header), entries=entries, until=until, ended=ended)) is None:
            unknown = entries and ignored is None
            unknown = unknown and _line(held, change, len(header), entries=True, until=EVER, ended=ended) is not None
            (moved if unknown else refused).append(change)
        else:
            entered.append((at, replace(change, becomes=line)))
    _enter(lines, plain, entered)
    return Carried(
        "\n".join(lines),
        tuple(newer),
        tuple(refused),
        tuple(unreadable),
        tuple(gone),
        tuple(moved),
        tuple(change for _at, change in entered),
    )


def _enter(lines: list[str], plain: Sequence[str], entered: Sequence[tuple[int | None, Change]]) -> None:
    """Put each new line at the place of the one it replaces, and then those of the rows without one at theirs."""
    for at, change in entered:
        if at is not None:
            lines[at] = change.becomes + lines[at][len(plain[at]) :]
    for at, change in entered:
        if at is None:
            _insert(lines, change, apart="" in plain[1:-1])


def _plain(lines: list[str]) -> list[str]:
    """The lines of a text split at each LF, without the CR of a CRLF. Nothing ends the last one, so a CR stays there
    as the control character it is."""
    return [*(line.removesuffix("\r") for line in lines[:-1]), lines[-1]]


def _fields(line: str) -> tuple[str, ...]:
    return lists.fields(line) or ()


def _run(name: str, line: str) -> tuple[str, ...]:
    """The columns of a line of the list `name` a run sets: those between the name of the row and its ignore."""
    return _fields(line)[1 : len(FORMS[name].header) - 1]


def _standing(lines: Sequence[str], places: Sequence[int], change: Change) -> int | None:
    """The place of the one line of the row that still holds the run from before, whatever else of it changed."""
    if len(places) != 1 or _fields(change.was)[:1] != (change.entry,):
        return None
    return places[0] if _run(change.list, lines[places[0]]) == _run(change.list, change.was) else None


def _formed(name: str, line: str, columns: int) -> bool:
    """Whether a line has a number of columns the list `name` knows, below a header of so many `columns`, and can be
    taken apart as it is written."""
    form, found = FORMS[name], lists.written(line)
    width = len(form.header)
    known = (width - 1, width, width + len(form.fixed))
    return found is not None and len(found) in known and len(found) <= max(columns, width)


def _line(
    held: str | None, change: Change, columns: int, *, entries: bool, until: datetime | None, ended: datetime
) -> str | None:
    """The line the list gets for the change below a header of so many `columns`, None when it takes none. `held` is the
    line of the row there, None for a row without one, and `until` the end of the ignore the row has on develop, None
    without one or where the hub does not know it: the line as it is written never has a later one. One that has come
    before the run is none, and the run was not after `ended` (`rules.ignored`). By its maximum the line as it is
    written is good or not, as the change says (`_agrees`)."""
    if held is None or held == change.was:
        line = change.becomes if _fits(change, columns, new=held is None) else None
    elif _formed(change.list, change.becomes, len(lists.HEADERS[change.list])):
        line = _onto(held, change, entries=entries)
    else:
        line = None
    row = None if line is None else lists.row_of(change.list, line)
    if line is None or row is None or row.ignored_unreadable or not _agrees(row, change):
        return None
    if holds(row, ended):
        return line if row.ignored_until is not None and until is not None and row.ignored_until <= until else None
    return _ending(line, row, held, change.list, until, ended=ended) if entries else line


def _ending(
    line: str, row: lists.Row, held: str | None, name: str, until: datetime | None, *, ended: datetime
) -> str | None:
    """The `line` without an ignore beside entries (module docstring): with the time of its own run in that column, and
    never one after `ended`, when it is bad and takes the place of a good run, or of a line that says such a time
    itself. Not while the row has an ignore on develop (`until`), which somebody set after that good run: an entry says
    it and goes on to."""
    before = None if held is None else lists.row_of(name, held)
    if before is None or row.at is None or good(row):
        return line
    at = at_most(row.at, ended)
    if until is not None and until > at:
        return line
    if not good(before) and (before.ignored_until is None or holds(before, ended)):
        return line
    return with_ignore(name, line, f"{at.astimezone(UTC):%Y-%m-%dT%H:%M:%SZ}")


def with_ignore(name: str, line: str, until: str) -> str | None:
    """A line of the list `name` with this text as its ignore and everything else as it is written, None for one that
    cannot be taken apart."""
    found, width = lists.written(line), len(FORMS[name].header)
    return None if found is None else ",".join((*found[: width - 1], until, *found[width:]))


def _agrees(row: lists.Row, change: Change) -> bool:
    """Whether the row as it is written is good exactly when what the change was judged by is (`Change.judged`), by the
    one maximum of this row: a duration a script rounded never turns what the VM found around."""
    if change.judged is None:
        return good(row) == good(lists.row_of(change.list, change.becomes))
    return good(row) == (change.judged <= limit(row))


def _until(name: str, line: str | None) -> datetime | None:
    """The end of the ignore a line of the list `name` says."""
    row = None if line is None else lists.row_of(name, line)
    return None if row is None else row.ignored_until


def _onto(held: str, change: Change, *, entries: bool) -> str:
    """Develop's line `held` of the row with the new values of the run. Everything else stays as develop has it: the
    name, the maximum, its reason and the number of columns. A good result ends the ignore, judged by the maximum the
    line has on develop. With any other one it is that of `held` in a list without entries, and none once `held` left
    the overrun it was given for. Beside entries `held` may say one that was taken back, so there it is that of the new
    line, which was judged by the row with its entries (`agent_hub.measuring.publish.sound`)."""
    now, new = lists.written(held) or (), lists.written(change.becomes) or ()
    width = len(FORMS[change.list].header)
    run, fixed = (now[0], *new[1 : width - 1]), now[width:]
    ended = good(lists.row_of(change.list, ",".join((*run, "", *fixed))))
    ended = ended or (not entries and has_left(lists.row_of(change.list, held)))
    ignore = "" if ended else _ignore(new if entries else now, width)
    kept = (ignore, *fixed) if ignore or len(now) >= width else ()
    return ",".join((*run, *kept))


def _ignore(line: Sequence[str], width: int) -> str:
    """The ignore among the columns of a line, empty for a line from before that column."""
    return line[width - 1] if len(line) >= width else ""


def _never(line: str) -> bool:
    return _fields(line)[1:3] == ("0", "0")


def _fits(change: Change, columns: int, *, new: bool) -> bool:
    """Whether the line may stand below a header of so many `columns`, as the only one of its row when it is `new`: a
    maximum stands only below a header with it, and there a new line needs one. The maximum of a new line is at most the
    default one, which its script gives, and it has no reason: a person gives that one. The checks of the repositories
    are red for a row without a maximum and for a higher one without a reason, but the pull request of a run does not
    run them, so develop would turn red only after the merge."""
    form = FORMS[change.list]
    width = len(form.header)
    found = lists.fields(change.becomes)
    if found is None or len(found) > max(columns, width):
        return False
    return not (new and form.fixed) or _by_default(lists.written(change.becomes), width, needed=columns > width)


def _by_default(line: tuple[str, ...] | None, width: int, *, needed: bool) -> bool:
    """`needed`: whether the list has the column of the maximum, so that the line must have one."""
    if line is None:
        return False
    maximum, reason = (*line[width:], "", "")[:2]
    if reason or not maximum:
        return not (reason or needed)
    return _MAXIMUM.fullmatch(maximum) is not None and int(maximum) <= DEFAULT_MAXIMUM


def _read(lines: Sequence[str]) -> tuple[dict[str, list[int]], list[str]]:
    """The places of the readable lines below the header by their first field, and the other lines there as `_in`
    compares them."""
    named, odd = dict[str, list[int]](), list[str]()
    for at, line in enumerate(lines[1:], 1):
        found = lists.fields(line)
        if found is None:
            odd.append(_APART.sub("", line))
        else:
            named.setdefault(found[0], []).append(at)
    return named, odd


def _in(odd: Iterable[str], entry: str) -> bool:
    """Whether a line that is not one readable record has the name in it. It may be the line of another row whose name
    holds this one, and this row then waits as well: no row ever gets a second line."""
    own = _APART.sub("", entry)
    return any(own in line for line in odd)


def _order(entry: str, name: str) -> tuple[str, str]:
    """The order of a list: its response times by the path, then the method, its test runs by their name."""
    method, _, path = entry.partition(" ")
    return (path, method) if name == TIMES else (entry, "")


def _insert(lines: list[str], change: Change, *, apart: bool) -> None:
    """Put the line of a new row at its place, with the line end of the header and the blank line between two rows the
    file has."""
    own, plain = _order(change.entry, change.list), _plain(lines)
    end = lines[0][len(plain[0]) :]
    blank = [end] if apart else []
    for at, line in enumerate(plain[1:], 1):
        if line and _order((_fields(line) or ("",))[0], change.list) > own:
            lines[at:at] = [change.becomes + end, *blank]
            return
    if lines[-1] == "":
        lines[-1:] = [*blank, change.becomes + end, ""]
    else:  # nothing ends the last line, so nothing ends the new one either
        lines[-1] += end
        lines += [*blank, change.becomes]
