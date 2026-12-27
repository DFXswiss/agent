"""The rows a measuring run renewed, carried into the lists of the newest head of develop (ADR-2852).

A run measures one commit, and develop moves on while it does. The VM that entered the results reports each line of a
list it changed, as it was and as it is; a line is replaced only where it still stands as it was. A row somebody renewed
meanwhile keeps the newer line, so the commit never takes back a result of develop and never has a conflict in a list.
The lines are content of the repository's scripts, taken over as they are.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from agent_hub.measuring.store import Change


@dataclass(frozen=True)
class Carried:
    """The text of the list with the changes, and the entries whose line is another one by now."""

    text: str
    newer: tuple[str, ...]


def carry(text: str, changes: Iterable[Change]) -> Carried:
    lines = text.split("\n")
    places = {line: at for at, line in enumerate(lines)}
    newer = []
    for change in changes:
        at = places.get(change.was)
        if at is None:
            newer.append(change.entry)
        else:
            lines[at] = change.becomes
    return Carried("\n".join(lines), tuple(newer))
