"""The rows a measuring run renewed, carried into the lists of the newest head of develop (ADR-2852).

A run measures one commit, and develop moves on while it does. The VM that entered the results reports each line of a
list it changed, as it was and as it is; a line is replaced only where it still stands as it was. A row somebody renewed
meanwhile keeps the newer line, so the commit never takes back a result of develop and never has a conflict in a list.
In a list with entries beside it (ADR-3245) the file may have no line for a row because only an entry names it. Such a
row comes with one that never ran as it was, and gets its line at its place. If develop removed the row meanwhile, an
entry says so and keeps it gone. A list without entries has a line for every row, so there the row has left the list.
The lines are content of the repository's scripts, taken over as they are.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from agent_hub.measuring.rules import DEFAULT_MAXIMUM
from agent_hub.measuring.store import Change
from agent_hub.pulls import lists
from agent_hub.pulls.lists import FORMS, TIMES

_MAXIMUM = re.compile(r"[1-9][0-9]{0,8}")


@dataclass(frozen=True)
class Carried:
    """The text of the list with the changes, the entries whose line is another one by now, and the changes the list
    does not take (`_fits`): those rows stay as they were."""

    text: str
    newer: tuple[str, ...]
    refused: tuple[Change, ...] = ()


def carry(text: str, changes: Iterable[Change], *, entries: bool) -> Carried:
    """The list with the changes; `entries`: whether it has entries beside it (module docstring)."""
    lines = text.split("\n")
    places = {line: at for at, line in enumerate(lines)}
    newer, refused, added = [], [], []
    columns = len(_fields(lines[0]))
    for change in changes:
        at = places.get(change.was)
        if at is None and not (entries and _never(change.was) and not _named(lines, change.entry)):
            newer.append(change.entry)
        elif not _fits(change, columns, new=at is None):
            refused.append(change)
        elif at is None:
            added.append(change)
        else:
            lines[at] = change.becomes
    for change in added:
        _insert(lines, change, apart="\n\n" in text)
    return Carried("\n".join(lines), tuple(newer), tuple(refused))


def _fields(line: str) -> tuple[str, ...]:
    return lists.fields(line) or ()


def _never(line: str) -> bool:
    return _fields(line)[1:3] == ("0", "0")


def _fits(change: Change, columns: int, *, new: bool) -> bool:
    """Whether the line may stand below a header of so many `columns`, as the only one of its row when it is `new`: a
    maximum stands only below a header with it. The maximum of a new line is at most the default one, which its script
    gives, and it has no reason: a person gives that one. Each repository's check is red for a higher maximum without a
    reason, but the pull request of a run does not run that check, so develop would turn red only after the merge."""
    form = FORMS[change.list]
    width = len(form.header)
    found = lists.fields(change.becomes)
    if found is None or len(found) > max(columns, width):
        return False
    return not (new and form.fixed) or _by_default(lists.written(change.becomes), width)


def _by_default(line: tuple[str, ...] | None, width: int) -> bool:
    if line is None:
        return False
    maximum, reason = (*line[width:], "", "")[:2]
    if maximum and (_MAXIMUM.fullmatch(maximum) is None or int(maximum) > DEFAULT_MAXIMUM):
        return False
    return not reason


def _named(lines: Iterable[str], entry: str) -> bool:
    return any(_fields(line)[:1] == (entry,) for line in lines)


def _order(entry: str, name: str) -> tuple[str, str]:
    """The order of a list: its response times by the path, then the method, its test runs by their name."""
    method, _, path = entry.partition(" ")
    return (path, method) if name == TIMES else (entry, "")


def _insert(lines: list[str], change: Change, *, apart: bool) -> None:
    """Put the line of a new row at its place, with the blank line between two rows the file has."""
    own = _order(change.entry, change.list)
    for at, line in enumerate(lines[1:], 1):
        if line and _order((_fields(line) or ("",))[0], change.list) > own:
            lines[at:at] = [change.becomes, ""] if apart else [change.becomes]
            return
    end = len(lines) - (lines[-1] == "")
    lines[end:end] = ["", change.becomes] if apart else [change.becomes]
