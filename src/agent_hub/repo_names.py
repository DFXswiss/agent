"""The names a repository has and had on GitHub, in the memory of this process (ADR-1137, `hub.repo_former_name`).

GitHub keeps a repository's ID when it is renamed, and its name may go to another repository later. So a name given by a
person, a session or a versioned list is looked up here before it is compared with a stored one. The rows are written
by `agent_hub.pulls.renames`, which also rewrites every stored name; `load` reads them after such a write, with every
pass of the list of the core repositories and every minute. No function here asks the database or GitHub, so a request
may call them.

A former name counts for the renamed repository until another repository takes it (`taken`). From then on the name is
that other repository's: `present` leaves it as it is, and no rule a versioned list gives the renamed repository under
it holds for the other one (`entry`).

This module imports nothing of the hub: `agent_hub.github_access` and the rules of auto-merge read it.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

SETTLED_SECONDS = 60.0
"""How long after a rename GitHub must have been asked for its list of repositories to name the new name for sure."""


@dataclass(frozen=True)
class Former:
    """A name (`name`) a repository had before, in lower case, and the one it has now."""

    name: str
    present: str
    renamed: datetime
    taken: datetime | None = None
    """Since when another repository has the name."""


class _Known:
    """What `load` last read, replaced as one value."""

    rows: tuple[Former, ...] = ()


READ = (
    "SELECT full_name, present_name, max(renamed_at), max(taken_at) FROM hub.repo_former_name"
    " WHERE full_name <> present_name GROUP BY full_name, present_name ORDER BY max(renamed_at) DESC, full_name"
)
"""Every former name once, whichever organizations know the repository; the newest rename first."""


def load(connection: Any) -> None:
    """Read the former names again."""
    learn(Former(*row) for row in connection.execute(READ).fetchall())


def learn(rows: Iterable[Former]) -> None:
    """Take these former names in place of the ones known before."""
    _Known.rows = tuple(rows)


def present(name: str) -> str:
    """The name in lower case the repository `name` has now: another one where `name` is its former name and no other
    repository took it."""
    lower = name.lower()
    return next((row.present for row in _Known.rows if row.name == lower and row.taken is None), lower)


def renamed(name: str) -> bool:
    """Whether the repository that is called `name` now had another name before."""
    lower = name.lower()
    return any(row.present == lower for row in _Known.rows)


def listed(name: str, beside: Collection[str]) -> str:
    """The present name of the repository a versioned list names `name`, in lower case. A list written before the rename
    means the renamed repository, also once another one took the name; a list that names the new name too (`beside`,
    every name of the list in lower case) means the one that has the name now."""
    lower = name.lower()
    found = next((row for row in _Known.rows if row.name == lower), None)
    return lower if found is None or (found.taken is not None and found.present in beside) else found.present


def entry[Entry](known: Mapping[str, Entry], name: str) -> Entry | None:
    """What a versioned list, by name in lower case, says of the repository that is called `name` now."""
    lower = name.lower()
    names = [lower, *(row.name for row in _Known.rows if row.present == lower)]
    return next((known[key] for key in names if key in known and listed(key, known) == lower), None)


def named(names: Collection[str], name: str) -> bool:
    """Whether a versioned list, as names in lower case, names the repository that is called `name` now."""
    return entry(dict.fromkeys(names, True), name) is True


def moved(installed: Collection[str], asked: float | None) -> Mapping[str, str]:
    """The names of `installed`, GitHub's answer of the wall time `asked`, that are older than a rename the hub knows,
    each with the present one. An answer GitHub gave later decides by itself."""
    if asked is None:
        return {}
    return {
        row.name: row.present
        for row in _Known.rows
        if row.taken is None
        and row.name in installed
        and row.present not in installed
        and asked < row.renamed.timestamp() + SETTLED_SECONDS
    }
