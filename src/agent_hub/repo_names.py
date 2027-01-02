"""The names a repository has and had on GitHub, in the memory of this process (ADR-1137, `hub.repo_former_name`).

GitHub keeps a repository's ID when it is renamed, and its name may go to another repository later. So a name given by a
person, a session or a versioned list is looked up here before it is compared with a stored one. The rows are written
by `agent_hub.pulls.renames`, which also rewrites every stored name; `load` reads them after such a write, with every
pass of the list of the core repositories and every minute. No function here asks the database or GitHub, so a request
may call them.

A former name counts for the renamed repository until another repository takes it (`taken`). From then on the name is
that other repository's: `present` leaves it as it is, and no rule a versioned list gives the renamed repository under
it holds for the other one (`entry`). A name several repositories had means in a versioned list the one that had it
first (`listed`), for the list was written for that one. One constant is not looked up here: the adopters of the visual
baseline carry (`agent_hub.automerge.rules.visual_copy`), whose text is the guard's unchanged, keep their pinned name.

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
    first: datetime | None = None
    """When the repository left the name for the first time; None: with `renamed`. The times at which repositories had
    one name do not overlap, so this orders them by who had it first."""


class _Known:
    """What `load` last read, replaced as one value."""

    rows: tuple[Former, ...] = ()


READ = (
    "SELECT full_name, present_name, max(renamed_at), max(taken_at), min(first_renamed_at) FROM hub.repo_former_name"
    " GROUP BY full_name, present_name ORDER BY max(renamed_at) DESC, full_name"
)
"""Every name a repository left once, whichever organizations know it, also one it has again; the newest rename
first."""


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
    return any(row.present == lower != row.name for row in _Known.rows)


def _holders(lower: str) -> list[Former]:
    """The repositories that left the name `lower`, the one that had it first at the front."""
    found = [row for row in _Known.rows if row.name == lower]
    return sorted(found, key=lambda row: (row.first or row.renamed, row.taken is None, row.taken or row.renamed))


def listed(name: str, beside: Collection[str]) -> str:
    """The present name of the repository a versioned list names `name`, in lower case: of those that had the name, the
    one that had it first, also once other ones took it. One the list names by its new name too (`beside`, every name of
    the list in lower case) is not meant where another one took the name: then it is the next that had it, and at last
    the one that has it now."""
    lower = name.lower()
    for row in _holders(lower):
        if row.present == lower or row.taken is None or row.present not in beside:
            return row.present
    return lower


def stands(name: str) -> str:
    """SQL for the stored name of the repository a versioned list names `name` alone, as `listed` answers it, for a
    statement that compares a column with a constant of the code."""
    lower = name.lower()
    return (
        f"coalesce((SELECT h.present_name FROM hub.repo_former_name h WHERE h.full_name = '{lower}'"
        f" ORDER BY h.first_renamed_at, h.taken_at, h.github_id LIMIT 1), '{lower}')"
    )


def entry[Entry](known: Mapping[str, Entry], name: str) -> Entry | None:
    """What a versioned list, by name in lower case, says of the repository `name`, given by its name of now or by a
    former one (`present`)."""
    lower = present(name)
    names = [lower, *(row.name for row in _Known.rows if row.present == lower)]
    return next((known[key] for key in names if key in known and listed(key, known) == lower), None)


def named(names: Collection[str], name: str) -> bool:
    """Whether a versioned list, as names in lower case, names the repository `name` (`entry`)."""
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
