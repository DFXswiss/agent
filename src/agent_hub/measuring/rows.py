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

import csv
from collections.abc import Iterable
from dataclasses import dataclass

from agent_hub.measuring.store import Change
from agent_hub.pulls.lists import FORMS, TIMES


@dataclass(frozen=True)
class Carried:
    """The text of the list with the changes, and the entries whose line is another one by now or does not fit there
    (`_fits`)."""

    text: str
    newer: tuple[str, ...]


def carry(text: str, changes: Iterable[Change], *, entries: bool) -> Carried:
    """The list with the changes; `entries`: whether it has entries beside it (module docstring)."""
    lines = text.split("\n")
    places = {line: at for at, line in enumerate(lines)}
    newer = []
    added = []
    columns = len(_fields(lines[0]))
    for change in changes:
        at = places.get(change.was)
        if not _fits(change, columns, new=at is None):
            newer.append(change.entry)
        elif entries and at is None and _fields(change.was)[1:3] == ["0", "0"] and not _named(lines, change.entry):
            added.append(change)
        elif at is None:
            newer.append(change.entry)
        else:
            lines[at] = change.becomes
    for change in added:
        _insert(lines, change, apart="\n\n" in text)
    return Carried("\n".join(lines), tuple(newer))


def _fields(line: str) -> list[str]:
    try:
        return next(csv.reader([line]), [])
    except csv.Error:
        return []


def _fits(change: Change, columns: int, *, new: bool) -> bool:
    """Whether the line may stand below a header of so many `columns`, as the only one of its row when it is `new`: a
    maximum stands only below a header with it. A new line may have the default one its script gives, but no reason: a
    person gives that one, and each repository's check is red for a higher maximum without it."""
    width = len(FORMS[change.list].header)
    fields = _fields(change.becomes)
    return len(fields) <= max(columns, width) and not (new and any(fields[width + 1 :]))


def _named(lines: Iterable[str], entry: str) -> bool:
    return any(_fields(line)[:1] == [entry] for line in lines)


def _order(entry: str, name: str) -> tuple[str, str]:
    """The order of a list: its response times by the path, then the method, its test runs by their name."""
    method, _, path = entry.partition(" ")
    return (path, method) if name == TIMES else (entry, "")


def _insert(lines: list[str], change: Change, *, apart: bool) -> None:
    """Put the line of a new row at its place, with the blank line between two rows the file has."""
    own = _order(change.entry, change.list)
    for at, line in enumerate(lines[1:], 1):
        if line and _order((_fields(line) or [""])[0], change.list) > own:
            lines[at:at] = [change.becomes, ""] if apart else [change.becomes]
            return
    end = len(lines) - (lines[-1] == "")
    lines[end:end] = ["", change.becomes] if apart else [change.becomes]
