"""The two bounded passes that keep the rows and the hub's store of large bytes in step (ADR-5846 sections 4 and 6).

The database decides, the directory follows. A write puts the bytes first and the row after them, and every removal
removes rows only. So two differences can exist, and each pass finds one of them. Both work kind by kind
(`blobs.KINDS`), each kind with a position, sums and figures of its own, through the two statements its kind names.

**`sweep`: files without a row** (the job `storage.blob_sweep`). A pass reads at most `NAMES` directories of a kind,
in the order of the kind's 256 directories and of the names in each, and goes on where the pass before ended; after
the last directory the round is complete and the next begins. One statement reads the rows of the pass's names
(`Kind.referenced`: the live rows and, where the kind has one, the archive, for as long as it keeps them). A name with
a file no row names, with a file set aside or with an old temporary file is then judged alone, in a transaction of its
own that holds the name's lock (`blobs.hold`) and reads its rows again:

- a file that no row names is set aside (`.orphan`, its time set to now): the write whose transaction failed after
  it, or a value whose rows were removed by one of the rules that removed them before (for the kind `context`: the
  commit of a newer checkpoint, the expiry of an upload, the retention of a closed task, the cascade of a deleted task,
  the 72 hours of the archive, a removal by hand);
- a file set aside whose row is there and whose value has no other file is taken back (`recalled`: a restore of an
  older database, or a row another hub process committed late);
- any other file set aside goes once it has been set aside for `blobs.ORPHAN_KEEP_SECONDS`;
- a temporary file older than `blobs.TMP_KEEP_SECONDS` goes (a write that ended without its rename);
- a directory that holds nothing goes.

The software removes bytes nowhere else, and only bytes no row names: the rows are removed by the rules that existed
before, which this module does not change (KONZEPT E-66).

**`check`: rows without bytes** (the job `storage.blob_check`). A pass reads at most `STATEMENTS` pages of `ROWS` rows
of a kind (`Kind.page`) in the order of its key and goes on where the pass before ended. For a row of the place `store`
it asks the store for the size of its file: a file set aside is taken back, a missing file and a file of another size
are findings. Each is logged as an error (at most `NAMED` rows per pass, every round with its totals) and counted:
`agent_hub_blob_store_missing` and `agent_hub_blob_store_wrong_size` of `agent_hub.prom` show the totals of the last
complete round per kind. The check repairs nothing else and deletes nothing: a value whose bytes are gone stays a row,
its read fails loudly, and a person decides. The same round counts the rows and bytes of each place, so the figures of
the store come from the rows and never from the directory.

Both passes keep their positions and running sums in the process (`Sweep`, `Check`): a new process begins at the first
directory and the first row, and shows a round's figures once it has completed one. Every statement reads a bounded
number of rows through an index; the file system is read in the job's thread.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

import psycopg
from psycopg_pool import ConnectionPool

from agent_hub.db.pool import transaction
from agent_hub.storage import blobs

Pool = ConnectionPool[psycopg.Connection[Any]]
LOG = logging.getLogger("agent_hub.storage")
NAMES = 200
"""Directories of names a pass of the sweep reads per kind."""
ROWS = 1000
"""Rows a statement of the check reads."""
STATEMENTS = 5
"""Statements a pass of the check runs per kind."""
NAMED = 20
"""Findings a pass of the check logs one by one per kind; the round's totals name the rest."""
_ROUND = ("missing", "wrong_size", "rows_in_store", "bytes_in_store", "rows_in_column", "bytes_in_column")


@dataclass
class Sweep:
    """Where the sweep of one kind stands in this process, and the sums of its running round."""

    shard: int = 0
    after: str = ""
    files: int = 0
    file_bytes: int = 0
    orphan_files: int = 0
    rounds: int = 0


@dataclass
class Check:
    """Where the check of one kind stands in this process, and the sums of its running round."""

    after: tuple[str, int] | None = None
    sums: dict[str, int] = field(default_factory=dict)
    rounds: int = 0

    def add(self, name: str, count: int = 1) -> None:
        self.sums[name] = self.sums.get(name, 0) + count


def _batch(store: blobs.DirectoryStore, kind: blobs.Kind, state: Sweep, names: int) -> tuple[list[str], bool]:
    """The next names of the round, at most `names`, and whether the round ends with them."""
    batch: list[str] = []
    while True:
        wanted = names - len(batch)
        found = store.names(kind.name, state.shard, state.after, wanted)
        batch += found
        if len(found) == wanted:
            state.after = found[-1]
            return batch, False
        state.shard, state.after = state.shard + 1, ""
        if state.shard == blobs.SHARDS:
            state.shard = 0
            return batch, True


def _rows(connection: psycopg.Connection[Any], kind: blobs.Kind, names: list[str]) -> dict[str, set[int]]:
    named: dict[str, set[int]] = {}
    for name, index in connection.execute(kind.referenced, {"names": names}):
        named.setdefault(str(name), set()).add(int(index))
    return named


def _due(entries: list[blobs.Entry], rows: set[int], now: float) -> bool:
    """Whether a name's directory needs the judgement under its lock."""
    if not entries:
        return True
    return any(
        entry.orphan
        or (entry.temporary and entry.mtime < now - blobs.TMP_KEEP_SECONDS)
        or (entry.index is not None and entry.index not in rows)
        for entry in entries
    )


def _judge(store: blobs.DirectoryStore, kind: str, name: str, rows: set[int], now: float) -> None:
    """Bring one name's directory in step with its rows (module docstring); the caller holds the name's lock."""
    entries = store.entries(kind, name)
    live = {entry.index for entry in entries if entry.index is not None and not entry.orphan}
    for entry in entries:
        index = entry.index
        if entry.temporary:
            if entry.mtime < now - blobs.TMP_KEEP_SECONDS:
                store.remove_temporary(kind, name, entry.name)
                blobs.FIGURES.add(kind, "temporary_removed")
        elif index is None:
            continue  # no file of the store: left as it is
        elif not entry.orphan:
            if index not in rows and store.forget(kind, name, index, now):
                blobs.FIGURES.add(kind, "orphans_set_aside")
        elif index in rows and index not in live:
            if store.recall(kind, name, index):
                blobs.FIGURES.add(kind, "recalled")
                LOG.warning("storage.blob_sweep recalled kind=%s name=%s index=%d", kind, name, index)
        elif entry.mtime < now - blobs.ORPHAN_KEEP_SECONDS:
            removed = store.drop(kind, name, index)
            blobs.FIGURES.add(kind, "orphans_removed")
            blobs.FIGURES.add(kind, "orphan_bytes_removed", removed)
    store.remove_empty(kind, name)


def sweep(
    pool: Pool, store: blobs.DirectoryStore, kind: blobs.Kind, state: Sweep, now: float, *, names: int = NAMES
) -> int:
    """One pass of the sweep of one kind at Unix time `now` (module docstring); the number of names it judged under
    their lock."""
    batch, ends = _batch(store, kind, state, names)
    judged = 0
    if batch:
        with transaction(pool) as connection:
            named = _rows(connection, kind, batch)
        for name in batch:
            entries = store.entries(kind.name, name)
            for entry in entries:
                if entry.index is not None:
                    state.files += not entry.orphan
                    state.orphan_files += entry.orphan
                    state.file_bytes += 0 if entry.orphan else entry.size
            if not _due(entries, named.get(name, set()), now):
                continue
            with transaction(pool) as connection:
                blobs.hold(connection, kind.name, name)
                _judge(store, kind.name, name, _rows(connection, kind, [name]).get(name, set()), now)
            judged += 1
    if ends:
        sums = {"files": state.files, "file_bytes": state.file_bytes, "orphan_files": state.orphan_files}
        blobs.FIGURES.set(kind.name, sums)
        state.files = state.file_bytes = state.orphan_files = 0
        state.rounds += 1
    return judged


def _found(kind: str, state: Check, left: int, what: str, *, name: str, index: int) -> int:
    """Count one finding of the check and log it while the pass may still name one; what it may still name after."""
    state.add(what)
    if left > 0:
        LOG.error("storage.blob_check %s kind=%s name=%s index=%d", what, kind, name, index)
    return left - 1


def _look(store: blobs.Store, kind: str, state: Check, row: tuple[Any, ...], left: int) -> int:
    """Judge one row of the check (module docstring); how many findings the pass may still name."""
    name, index, place, size = str(row[0]), int(row[1]), row[2], int(row[3] or 0)
    if place != blobs.STORE:
        state.add("rows_in_column")
        state.add("bytes_in_column", size)
        return left
    state.add("rows_in_store")
    state.add("bytes_in_store", size)
    held = store.has(kind, name, index)
    if held is None and store.recall(kind, name, index):
        blobs.FIGURES.add(kind, "recalled")
        LOG.warning("storage.blob_check recalled kind=%s name=%s index=%d", kind, name, index)
        held = store.has(kind, name, index)
    if held is None:
        return _found(kind, state, left, "missing", name=name, index=index)
    if held != size:
        return _found(kind, state, left, "wrong_size", name=name, index=index)
    return left


def check(
    pool: Pool, store: blobs.Store, kind: blobs.Kind, state: Check, *, rows: int = ROWS, statements: int = STATEMENTS
) -> int:
    """One pass of the check of one kind (module docstring); the number of rows it read."""
    read, left = 0, NAMED
    for _ in range(statements):
        with transaction(pool) as connection:
            page = connection.execute(kind.page, (*(state.after or kind.first), rows)).fetchall()
        for row in page:
            left = _look(store, kind.name, state, row, left)
        read += len(page)
        if len(page) == rows:
            state.after = (str(page[-1][0]), int(page[-1][1]))
            continue
        totals = {name: state.sums.get(name, 0) for name in _ROUND}
        blobs.FIGURES.set(kind.name, totals)
        if totals["missing"] or totals["wrong_size"]:
            LOG.error(
                "storage.blob_check round kind=%s missing=%d wrong_size=%d rows=%d",
                kind.name,
                totals["missing"],
                totals["wrong_size"],
                totals["rows_in_store"],
            )
        state.after, state.sums, state.rounds = None, {}, state.rounds + 1
        break
    return read
