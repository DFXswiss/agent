"""The names a repository has and had on GitHub, in the memory of this process (ADR-1137, `hub.repo_former_name`).

GitHub keeps a repository's ID when it is renamed, and its name may go to another repository later. So a name given by a
person, a session or a versioned list is looked up here before it is compared with a stored one. The rows are written
by `agent_hub.pulls.renames`, which also rewrites every stored name; `load` reads them after such a write, with every
pass of the list of the core repositories and every minute. No function here asks the database or GitHub, so a request
may call them.

**The names of a transaction are its own until it is committed.** What `load` reads inside `until_commit`, which every
transaction of `agent_hub.db.pool` is, only that transaction's own work sees; its commit gives the names to the process,
and its rollback drops them. So no other writer stores a name of a rename that is taken back.

A former name counts for the renamed repository until another repository takes it (`taken`). From then on the name is
that other repository's: `present` leaves it as it is, and no rule a versioned list gives the renamed repository under
it holds for the other one (`entry`). A name several repositories had means in a versioned list the one that had it
first (`listed`), for the list was written for that one; each entry of a list means a repository of its own, by GitHub's
ID. One constant is not looked up here: the adopters of the visual baseline carry
(`agent_hub.automerge.rules.visual_copy`), whose text is the guard's unchanged, keep their pinned name.

This module imports nothing of the hub: `agent_hub.github_access`, the rules of auto-merge and the pool read it.
"""

from __future__ import annotations

import itertools
import threading
from collections.abc import Collection, Iterable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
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
    github_id: int | None = None

    @property
    def identity(self) -> int | str:
        """Which repository it is: GitHub's ID, or the present name where a caller gives none."""
        return self.present if self.github_id is None else self.github_id


@dataclass(frozen=True)
class _Names:
    """What one read of the names found, and its place in the order of the reads of this process."""

    rows: tuple[Former, ...]
    read: int


class _Known:
    """The names the process knows, replaced as one value, and the read they are of."""

    rows: tuple[Former, ...] = ()
    read: int = 0


class _Draft:
    """The names one transaction read, None before its first read, and whether it still runs."""

    names: _Names | None = None
    open: bool = True


_DRAFT: ContextVar[_Draft | None] = ContextVar("repo_names_draft", default=None)
_READS = itertools.count(1)
_LOCK = threading.Lock()
"""Held while the process takes names: a read that began earlier never replaces a later one."""

READ = (
    "WITH newest AS (SELECT DISTINCT ON (org_id, full_name, github_id) * FROM hub.repo_former_name"
    " ORDER BY org_id, full_name, github_id, held_from DESC)"
    " SELECT n.full_name, (SELECT p.present_name FROM hub.repo_former_name p WHERE p.github_id = n.github_id"
    " ORDER BY p.renamed_at DESC, p.org_id, p.full_name LIMIT 1), max(n.renamed_at), max(n.taken_at),"
    " min(n.first_renamed_at), n.github_id FROM newest n GROUP BY n.full_name, n.github_id"
    " ORDER BY max(n.renamed_at) DESC, n.full_name, n.github_id"
)
"""Every name a repository left once, whichever organizations know it, also one it has again, with the last time it had
it; the newest rename first. Its present name is the one of its newest rename."""


def _rows() -> tuple[Former, ...]:
    """The names as the caller may know them: those of its own open transaction, else those of the process."""
    draft = _open()
    return _Known.rows if draft is None or draft.names is None else draft.names.rows


def _open() -> _Draft | None:
    """The draft of the caller's transaction while that one runs: work it started may outlive it."""
    draft = _DRAFT.get()
    return draft if draft is not None and draft.open else None


def _publish(names: _Names) -> None:
    if names.read >= _Known.read:
        _Known.rows, _Known.read = names.rows, names.read


@contextmanager
def until_commit() -> Iterator[None]:
    """A block around one transaction (module docstring): the names `load` reads in it become the process's own when
    the block ends, which is after the commit, and are dropped when it raises."""
    before, draft = _DRAFT.get(), _Draft()
    _DRAFT.set(draft)
    try:
        yield
    finally:
        draft.open = False
        _DRAFT.set(before)
    if draft.names is not None:
        with _LOCK:
            _publish(draft.names)


def _read(connection: Any) -> _Names:
    number = next(_READS)  # before the statement: a read that began later saw at least as much
    return _Names(tuple(Former(*row) for row in connection.execute(READ).fetchall()), number)


def load(connection: Any) -> None:
    """Read the former names again: for the open transaction alone inside `until_commit`, else for the process."""
    draft = _open()
    if draft is not None:
        draft.names = _read(connection)
        return
    with _LOCK:
        _publish(_read(connection))


def learn(rows: Iterable[Former]) -> None:
    """Take these former names in place of the ones the process knew before."""
    with _LOCK:
        _Known.rows, _Known.read = tuple(rows), next(_READS)


def present(name: str) -> str:
    """The name in lower case the repository `name` has now: another one where `name` is its former name and no other
    repository took it."""
    lower = name.lower()
    return next((row.present for row in _rows() if row.name == lower and row.taken is None), lower)


def renamed(name: str) -> bool:
    """Whether the repository that is called `name` now had another name before."""
    lower = name.lower()
    return any(row.present == lower != row.name for row in _rows())


def _meant(lower: str) -> dict[int | str, str]:
    """The repositories that had or have the name `lower`, each with its present name: the one that had it first at the
    front, the one that has it now at the end."""
    rows = _rows()
    left = [row for row in rows if row.name == lower]
    left.sort(key=lambda row: (row.first or row.renamed, row.taken is None, row.taken or row.renamed))
    found = {row.identity: row.present for row in left}
    if all(row.taken is not None for row in left):
        holder = next((row.identity for row in rows if row.present == lower), lower)
        found.setdefault(holder, lower)
    return found


def _left(identity: int | str, name: str) -> tuple[bool, float]:
    """How late the repository had `name`: last where it has it now, else when it left it."""
    times = [row.renamed.timestamp() for row in _rows() if row.name == name != row.present and row.identity == identity]
    return (False, max(times)) if times else (True, 0.0)


def _bound(names: Iterable[str]) -> dict[str, str]:
    """The present name of the repository each of `names`, the names of one versioned list, means. Each means a
    repository of its own, by GitHub's ID: of those that had the name, the one that had it first and that no other name
    of the list means. Where two names mean one repository, the name it had later keeps it, for only that name was
    written after its rename. A name nobody is left for means the last of its own again."""
    wanted = {name: list(_meant(name).items()) for name in sorted(names)}
    turn = dict.fromkeys(wanted, 0)
    given: dict[int | str, str] = {}
    waiting = list(wanted)
    while waiting:
        name = waiting.pop()
        if turn[name] >= len(wanted[name]):
            continue
        identity = wanted[name][turn[name]][0]
        other = given.get(identity)
        if other is None or _left(identity, name) > _left(identity, other):
            given[identity] = name
            loser = other
        else:
            loser = name
        if loser is not None:
            turn[loser] += 1
            waiting.append(loser)
    return {name: found[min(turn[name], len(found) - 1)][1] for name, found in wanted.items()}


def listed(name: str, beside: Collection[str]) -> str:
    """The present name of the repository a versioned list names `name`, in lower case, where `beside` are all names of
    the list (`_bound`): of those that had the name, the one that had it first, also once other ones took it. So two
    entries whose repositories swapped their names each follow their own one, and where the list names a repository by
    its later name too, the former name means the next that had it, and at last the one that has it now."""
    lower = name.lower()
    if not any(row.name == lower for row in _rows()):
        return lower
    return _bound({lower, *(other.lower() for other in beside)})[lower]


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
    names = [lower, *(row.name for row in _rows() if row.present == lower)]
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
        for row in _rows()
        if row.taken is None
        and row.name in installed
        and row.present not in installed
        and asked < row.renamed.timestamp() + SETTLED_SECONDS
    }
