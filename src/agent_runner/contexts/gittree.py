"""What of a session's repository directories is already in git (HOT-37, ADR-111 section 1; runner migration
`0043_git_tree`).

The workspace holds repositories as plain trees (`github.checkout` imports a commit without `.git`), and every change
reaches GitHub through `github.commit` and `github.push`. The runner therefore knows, per repository directory, which
commit the files came from and which blob each path had there:

- `record_checkout`: the imported commit (`pushed`: GitHub has it under the ref it was resolved from - not when it was
  named by its ID and the task made it here without a push); the earlier rows of the directory go (the directory was
  replaced).
- `record_commit`: a commit made from the directory, its tree = the parent's tree with the commit's entries applied -
  the parent's row, else the parent's tree as GitHub lists it (`parent_files`: the parent is the head of the branch at
  GitHub, which the runner need not have recorded - the head a merge commit's preparation took, a directory without a
  recorded state); `pushed` false - the object is on GitHub, no branch names it yet. When neither is
  known, `record_unknown` records the commit with `UNKNOWN` as its tree: it is the directory's reference all the same,
  and a checkpoint naming it counts nothing (`Tip.known`) - never every file of the directory as changed.
- `record_push`: the pushed commit becomes the directory's base, with its branch. A head `github.rebase` moved the
  branch to is none: the directory still holds the files from before it, until a `github.checkout` of that head.
  `record_push_of_task` marks the commit and the ones before it that the push brought as pushed for every session of the
  task on this device, whichever session pushed them here.
- `stands_on`: the commits the directory's workspace state stands on, which a commit's branch head must be
  (`agent_runner.github.commit`).
- `bases`: the newest base (`_BASE`) of every directory of a session; `tips` adds the newest unpushed commit after it:
  the reference a checkpoint carries instead of the workspace (`gitpart.Reference`, ADR-072 addendum 2026-12-12) and the
  tree its unsaved files are counted against (`gitpart.UnsavedCount`). `adopt_references` writes the references of a
  restored session, `adopt` the bases of one restored from a checkpoint before 2026-12-12
  (`agent_runner.contexts.restore`); `touch` refreshes the rows each checkpoint names once they are older than a day,
  without changing their order, and `prune` drops rows untouched for `KEEP_DAYS` only of sessions that ended or that
  the runner no longer has - never the rows of a session that has not ended, however long it is idle or suspended.
  Should the rows of a session still be gone, its next checkpoint adopts the references its newest checkpoint carried
  (`context_session.checkpoint_refs`, `agent_runner.contexts.checkpoint`).

Paths are relative to the repository directory; `files` is stored as gzip of canonical JSON (`encode`), or as
`UNKNOWN` for a commit whose tree the runner could not learn. `executable` (runner migration
`20270101173843_git_tree_executable`) holds the executable files of the commit in the same form, or NULL where nobody
knows whether the directory held git's modes: then a changed execute bit cannot be told, and the checkpoint's `git` is
no answer for the session's rest (ADR-4681 section 8, `agent_runner.contexts.checkpoint`).
"""

from __future__ import annotations

import gzip
import json
from collections.abc import Container, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Any

from psycopg import AsyncConnection

from agent_runner.contexts import store
from agent_runner.github import tarsafe
from agent_runner.sessions import records

KEEP_DAYS = 30
PRUNE_BATCH = 500
UNKNOWN = b""
"""The stored `files` of a commit whose tree the runner could not learn (`record_unknown`); never a gzip."""
REGULAR_MODES = frozenset({"100644", "100755"})
"""The modes of the files a checkout writes (`tarsafe.repack`: regular files only, no links or submodules)."""
EXECUTABLE = "100755"
"""The mode of an executable file, the value of every path of the stored `executable`."""
type Packed = tuple[bytes, bytes | None]
"""The stored `files` and `executable` of one row (`encode`, `encode_executable`)."""


@dataclass(frozen=True)
class Base:
    """A repository directory of the workspace at a commit: `files` maps each path to its blob SHA. Read with
    `decoded=False` (`tips`), `files` is empty and `packed` holds the stored form (`encode`) - decoding up to 100 000
    paths is left to a worker process (`offload.export_body`, `offload.strip`), never the daemon's event loop.
    `known` False: the commit's tree is `UNKNOWN` (`files` empty, nothing can be counted against it). `executable` are
    the paths of its executable files, None where the modes are not known; read with `decoded=False` it stays None and
    `packed_executable` holds the stored form (`Tip.executable` answers for both)."""

    dir: str
    repo: str
    commit: str
    branch: str | None
    files: Mapping[str, str]
    packed: bytes | None = field(default=None, compare=False, repr=False)
    known: bool = True
    executable: frozenset[str] | None = None
    packed_executable: bytes | None = field(default=None, compare=False, repr=False)
    pushed: bool = True
    """A branch at GitHub names the commit, as far as this device knows: False for one the task made and never pushed
    (`record_checkout`). Read by `bases` and `tips`; what is stored comes from the recording."""


_BASE = "(pushed OR branch IS NULL)"
"""The row is a state the directory was set to: a checkout or a pushed commit. A commit made from the directory names
the branch it was made for and is not pushed; a checkout of an unpushed commit names none (`record_checkout`)."""


def encode(files: Mapping[str, str]) -> bytes:
    return gzip.compress(json.dumps(dict(sorted(files.items())), separators=(",", ":")).encode(), mtime=0)


def decode(data: bytes) -> dict[str, str]:
    found: Any = json.loads(gzip.decompress(bytes(data)))
    if not isinstance(found, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in found.items()
    ):
        raise ValueError("git tree")
    return found


def encode_executable(paths: Iterable[str] | None) -> bytes | None:
    """The stored form of the executable paths (`encode`), None where the modes are not known."""
    return None if paths is None else encode(dict.fromkeys(paths, EXECUTABLE))


def mode_bits(paths: Iterable[str], executable: Container[str]) -> bytes:
    """The execute bits of a tree as the guest's export request carries them (guest change `CONTEXT-MODE-BITS`): bit
    `n % 8` of byte `n // 8` is set when the path at place `n` of `paths` in code point order is `executable`. At most
    12 500 bytes for 100 000 paths, however long they are."""
    listed = sorted(paths)
    bits = bytearray((len(listed) + 7) // 8)
    for place, path in enumerate(listed):
        if path in executable:
            bits[place // 8] |= 1 << place % 8
    return bytes(bits)


def applied(
    files: Mapping[str, str], executable: Iterable[str] | None, entries: Iterable[Mapping[str, Any]], *, modes: bool
) -> tuple[dict[str, str], frozenset[str] | None]:
    """The files and executable paths of a tree with a commit's `entries` applied (`record_commit`); the executable
    paths are known only with `modes` and when the tree's own are known."""
    found, kept = dict(files), set(executable or ())
    for entry in entries:
        path, sha = str(entry["path"]), entry.get("sha")
        kept.discard(path)
        if sha is None:
            found.pop(path, None)
        elif entry.get("type", "blob") == "blob":
            found[path] = str(sha)
            if entry.get("mode") == EXECUTABLE:
                kept.add(path)
    return found, frozenset(kept) if modes and executable is not None else None


async def _packed(base: Base) -> Packed:
    """The stored form of a tree, encoded in a worker process: up to 100 000 paths would hold the event loop."""
    from agent_runner.contexts import offload  # noqa: PLC0415 - `offload` imports this module

    if not base.known:
        return UNKNOWN, None
    if not base.files:  # the references of a restored session: nothing to walk
        return encode({}), encode_executable(base.executable)
    return await offload.pack_tree(base.files, base.executable)


async def _insert(conn: AsyncConnection[Any], session_id: str, base: Base, tree: Packed, *, pushed: bool) -> None:
    files, executable = tree
    await conn.execute(
        "INSERT INTO runner.git_tree (session_id, dir, commit_sha, repo, branch, files, pushed, executable)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT (session_id, dir, commit_sha) DO UPDATE SET"
        " repo = EXCLUDED.repo, branch = COALESCE(EXCLUDED.branch, runner.git_tree.branch), files = EXCLUDED.files,"
        " executable = EXCLUDED.executable, pushed = runner.git_tree.pushed OR EXCLUDED.pushed, updated_at = now()",
        (session_id, base.dir, base.commit, base.repo, base.branch, files, pushed, executable),
    )


def checked_out(listing: Mapping[str, tuple[str, str]]) -> dict[str, str]:
    """The `{path: blob}` a checkout records of a commit's leaf entries (`gitobj.flatten`: `{path: (mode, sha)}`):
    its regular files without protected names, as `tarsafe.repack` writes them - no link, no submodule."""
    return {path: sha for path, (mode, sha) in listing.items() if mode in REGULAR_MODES and not tarsafe.protected(path)}


_MADE_HERE = (
    "SELECT 1 FROM runner.git_tree t WHERE t.session_id = ANY(%s::uuid || ARRAY(SELECT o.id FROM runner.session s"
    " JOIN runner.session o ON o.task_id = s.task_id WHERE s.id = %s)) AND t.commit_sha = %s AND NOT t.pushed LIMIT 1"
)
"""A session of the same task on this device made the commit, and no push of it was recorded."""


async def record_checkout(conn: AsyncConnection[Any], session_id: str, base: Base) -> None:
    """The directory was replaced by the files of `base.commit` (`github.checkout`). Checked out by its branch the
    commit is pushed. Checked out by its ID (no branch) it is so unless the task made it here and never pushed it: that
    stays known, or the session would rest on a commit no branch names and call it saved (ADR-4681 section 8)."""
    pushed = True
    if base.branch is None:
        cur = await conn.execute(_MADE_HERE, (session_id, session_id, base.commit))
        pushed = await cur.fetchone() is None
    await _replace(conn, session_id, base, pushed=pushed)


async def _replace(conn: AsyncConnection[Any], session_id: str, base: Base, *, pushed: bool) -> None:
    tree = await _packed(base)  # before the earlier rows go
    await conn.execute("DELETE FROM runner.git_tree WHERE session_id = %s AND dir = %s", (session_id, base.dir))
    await _insert(conn, session_id, base, tree, pushed=pushed)


async def record_commit(
    conn: AsyncConnection[Any],
    session_id: str,
    *,
    directory: str,
    repo: str,
    branch: str,
    parent: str,
    commit: str,
    entries: Iterable[Mapping[str, Any]],
    parent_files: Mapping[str, str] | None = None,
    parent_executable: Iterable[str] | None = None,
    modes: bool = False,
) -> bool:
    """A commit of the directory (`github.commit`): the parent's tree - `parent_files` (`checked_out` of GitHub's
    listing), else the parent's row - with the commit's entries applied; False when neither is given nor recorded with
    its tree (nothing recorded: the caller asks GitHub, `commit._record`). Its executable files come the same way, from
    `parent_executable` beside `parent_files`; they are known only when the directory holds git's modes (`modes`,
    `checkout.modes_kept`) and the parent's are known. The trees are decoded, changed and encoded in a worker process
    (`offload.commit_tree`), never on the event loop."""
    from agent_runner.contexts import offload  # noqa: PLC0415 - `offload` imports this module

    files: bytes | Mapping[str, str]
    executable: bytes | Iterable[str] | None
    if parent_files is None:
        cur = await conn.execute(
            "SELECT files, executable FROM runner.git_tree WHERE session_id = %s AND dir = %s AND commit_sha = %s",
            (session_id, directory, parent),
        )
        row = await cur.fetchone()
        if row is None or bytes(row[0]) == UNKNOWN:
            return False
        files, executable = bytes(row[0]), None if row[1] is None else bytes(row[1])
    else:
        files, executable = parent_files, parent_executable
    tree = await offload.commit_tree(files, executable, entries, modes=modes)
    await _insert(conn, session_id, Base(directory, repo, commit, branch, {}), tree, pushed=False)
    return True


async def record_unknown(
    conn: AsyncConnection[Any], session_id: str, *, directory: str, repo: str, branch: str, commit: str
) -> None:
    """A commit of the directory whose tree the runner could not learn (neither recorded nor listed by GitHub): the
    directory's reference all the same (`record_push` makes it the base), with `UNKNOWN` as its tree."""
    await _insert(conn, session_id, Base(directory, repo, commit, branch, {}), (UNKNOWN, None), pushed=False)


async def record_push(conn: AsyncConnection[Any], session_id: str, branch: str, commit: str) -> int:
    """The commit reached the branch (`github.push`): it is the base of its directory from now on."""
    cur = await conn.execute(
        "UPDATE runner.git_tree SET pushed = true, branch = %s, updated_at = now()"
        " WHERE session_id = %s AND commit_sha = %s",
        (branch, session_id, commit),
    )
    return cur.rowcount


async def record_push_of_task(
    conn: AsyncConnection[Any], task_id: str, branch: str, commits: Iterable[str], *, wg_id: str, at: datetime
) -> list[str]:
    """`commits` are on `branch` at GitHub since a push of the task on this device: its commit, and the ones before it
    that the push brought. They are pushed for every session of the task here, whichever made them: an earlier session
    must not hold the task for a commit its successor saved, also as the base of an own one. A push on another device
    is not recorded here: its signed result alone is no proof (ADR-4681 section 8).
    The directories did not change, so each row keeps its place among those of its session: just after the base it was
    made on, which a checkpoint of an earlier runner may have given the same time, and before any later commit. That
    base can be an unpushed commit checked out by its ID (no branch, `record_checkout`). It is the first row of its
    directory and keeps its time: moved like the commit made on it, the order of their IDs would decide which one the
    directory stands on, and moved alone it would hide that commit, which is not saved yet. A commit nobody names here
    stays unsaved, and a push of another workgroup (`wg_id`) saves nothing, whatever task it names. The sessions whose
    commits were marked are asked again (`store.ask_again`), and returned; the caller wakes the export loop after its
    commit (`saved`)."""
    cur = await conn.execute(
        "UPDATE runner.git_tree t SET pushed = true, branch = COALESCE(t.branch, %s),"
        " updated_at = t.updated_at + interval '1 microsecond' * CASE WHEN t.branch IS NULL THEN 0 ELSE 1 END"
        " FROM runner.session s"
        " WHERE s.task_id = %s AND s.wg_id = %s AND t.session_id = s.id AND t.commit_sha = ANY(%s::text[])"
        " AND NOT t.pushed RETURNING t.session_id::text",
        (branch, task_id, wg_id, sorted(set(commits))),
    )
    found = sorted({str(row[0]) for row in await cur.fetchall()})
    await store.ask_again(conn, found, at=at)
    return found


def saved(context: Any) -> None:
    """A push saved commits of this device, and the transaction that asked their sessions again is committed: the export
    loop runs now (`contexts.env.ContextEnv.wake`), not at its next poll. Before the commit it would find nothing due
    and sleep until then."""
    from agent_runner.contexts.env import existing  # noqa: PLC0415 - the area's environment imports this module

    env = existing(context)
    if env is not None:
        env.wake.set()


async def stands_on(conn: AsyncConnection[Any], session_id: str, directory: str) -> list[str]:
    """The commits the workspace state of `directory` stands on, newest first (`commit.on_base`): its newest base
    (`_BASE`) - a checkout or a pushed commit, never a head of `github.rebase` - and a commit of it not pushed yet when
    that one is newer, which was made on that row; empty while the runner recorded no base of it (a session restored
    without references)."""
    cur = await conn.execute(
        f"SELECT DISTINCT ON ({_BASE}) commit_sha, {_BASE}, updated_at FROM runner.git_tree"
        f" WHERE session_id = %s AND dir = %s ORDER BY {_BASE}, updated_at DESC, commit_sha",
        (session_id, directory),
    )
    newest = {bool(row[1]): (str(row[0]), row[2]) for row in await cur.fetchall()}
    base, head = newest.get(True), newest.get(False)
    if base is None:
        return []
    return [head[0], base[0]] if head is not None and head[1] >= base[1] else [base[0]]


async def bases(conn: AsyncConnection[Any], session_id: str, *, decoded: bool = True) -> list[Base]:
    """The newest base (`_BASE`) of every directory of the session, by directory (`decoded` False: `Base.packed`)."""
    cur = await conn.execute(
        "SELECT DISTINCT ON (dir) dir, repo, commit_sha, branch, files, executable, pushed FROM runner.git_tree"
        f" WHERE session_id = %s AND {_BASE} ORDER BY dir, updated_at DESC, commit_sha",
        (session_id,),
    )
    found: list[Base] = []
    for row in await cur.fetchall():
        base = _base(row[0], row[1], row[2], row[3], row[4], decoded=decoded, executable=row[5])
        found.append(base if row[6] else replace(base, pushed=False))
    return found


def _base(
    directory: str,
    repo: str,
    commit: str,
    branch: str | None,
    data: bytes,
    *,
    decoded: bool,
    executable: bytes | None = None,
) -> Base:
    """A stored row as a `Base`; `executable` in its stored form (None: the modes are not known)."""
    if bytes(data) == UNKNOWN:
        return Base(directory, repo, commit, branch, {}, None if decoded else UNKNOWN, known=False)
    if decoded:
        paths = None if executable is None else frozenset(decode(executable))
        return Base(directory, repo, commit, branch, decode(data), executable=paths)
    packed = None if executable is None else bytes(executable)
    return Base(directory, repo, commit, branch, {}, bytes(data), packed_executable=packed)


@dataclass(frozen=True)
class Tip:
    """A repository directory of a session: its base (the newest pushed commit, or a checkout) and, when a commit made
    from the directory after it was not pushed yet, that commit (`head`, with its tree, or `UNKNOWN`: `known`)."""

    base: Base
    head: Base | None = None

    @property
    def unpushed(self) -> bool:
        """The directory stands on a commit no branch at GitHub names: with the directory its last trace goes
        (ADR-4681 section 8)."""
        return self.head is not None or not self.base.pushed

    @property
    def tree(self) -> Mapping[str, str]:
        """The `{path: blob}` the directory's unsaved files are counted against: the head's, else the base's."""
        return (self.head or self.base).files

    @property
    def known(self) -> bool:
        """Whether that tree is known: False for a commit recorded with `record_unknown` - a checkpoint naming it
        counts nothing (`Checkpointer._trees`)."""
        return (self.head or self.base).known

    @property
    def packed(self) -> bytes:
        """That tree in its stored form (`encode`): as read with `decoded=False`, else encoded from `tree`."""
        found = (self.head or self.base).packed
        return found if found is not None else encode(self.tree)

    @property
    def executable(self) -> bytes | None:
        """The executable files of that tree in their stored form (`encode_executable`), None where nobody knows
        whether the directory held git's modes."""
        found = self.head or self.base
        packed = found.packed_executable
        return packed if packed is not None else encode_executable(found.executable)


async def tips(conn: AsyncConnection[Any], session_id: str, *, decoded: bool = True) -> list[Tip]:
    """Per directory of the session with a base (`_BASE`): that base and the newest unpushed commit recorded after it
    (`Tip`; the reference a checkpoint carries, `gitpart.Reference`), by directory; `decoded` False leaves the trees
    packed (`Base.packed`) for a worker process."""
    found = await bases(conn, session_id, decoded=decoded)
    cur = await conn.execute(
        "SELECT DISTINCT ON (dir) dir, repo, commit_sha, branch, files, executable, updated_at FROM runner.git_tree"
        f" WHERE session_id = %s ORDER BY dir, updated_at DESC, {_BASE}, commit_sha",
        (session_id,),
    )
    newest = {row[0]: row for row in await cur.fetchall()}
    result: list[Tip] = []
    for base in found:
        row = newest.get(base.dir)
        if row is None or row[2] == base.commit:
            result.append(Tip(base))
            continue
        head = _base(row[0], row[1], row[2], row[3] or base.branch, row[4], decoded=decoded, executable=row[5])
        result.append(Tip(base, head))
    return result


async def adopt(conn: AsyncConnection[Any], session_id: str, found: Iterable[Base]) -> None:
    """The bases of a session restored from a checkpoint before 2026-12-12 (the ones its `git.json` v1 names)."""
    for base in found:
        await record_checkout(conn, session_id, base)


async def adopt_references(
    conn: AsyncConnection[Any], session_id: str, found: Iterable[tuple[str, str, str | None, str, str | None]]
) -> None:
    """The references of a restored session (`git.json` v2: `(dir, repo, branch, commit, head)`), without trees - a
    checkpoint holds none: each directory's commit as its base and an unpushed `head` after it, so the session's next
    checkpoint names them again until it checks the repository out (`record_checkout` then replaces them). A directory
    with such a base and no tree counts every file it has as changed (`gitpart.UnsavedCount`): the restored workspace
    starts without it. No file of it is tracked, so none is executable - known, not unknown. A `head` that is the commit
    itself says that the directory was a checkout of an unpushed commit (`checkpoint._reference`): it still is one."""
    none: frozenset[str] = frozenset()
    for directory, repo, branch, commit, head in found:
        detached = head == commit
        base = Base(directory, repo, commit, None if detached else branch, {}, executable=none)
        await _replace(conn, session_id, base, pushed=not detached)
        if head is not None and not detached:
            ahead = Base(directory, repo, head, branch, {}, executable=none)
            await _insert(conn, session_id, ahead, await _packed(ahead), pushed=False)


async def touch(conn: AsyncConnection[Any], session_id: str, found: Iterable[Tip]) -> int:
    """Refresh the rows of the directories a checkpoint names, so `prune` does not drop the reference of a session that
    made no git operation for `KEEP_DAYS` days before it ended; returns how many it moved. The times also say which
    commit a directory stands on (`tips`, `stands_on`), and a push can change them while a checkpoint runs. So only rows
    older than a day move - all of these directories, at every checkpoint - to just over a day ago and in the order they
    have: they stay before every newer row, and a push between the reading of `found` or of their order and this update
    changes none of it. They stand two microseconds apart: a push can still move one of them by a single microsecond
    (`record_push_of_task`), which must not give it the time of the next one. Rows an earlier runner gave the same time
    get the order `tips` reads them in: the unpushed commit after its base."""
    dirs = sorted({tip.base.dir for tip in found})
    if not dirs:
        return 0
    cur = await conn.execute(
        "UPDATE runner.git_tree t SET"
        " updated_at = now() - interval '1 day 1 second' + n.place * interval '2 microseconds'"
        f" FROM (SELECT dir, commit_sha, row_number() OVER (PARTITION BY dir ORDER BY updated_at, {_BASE} DESC,"
        " commit_sha DESC) AS place FROM runner.git_tree WHERE session_id = %(session)s AND dir = ANY(%(dirs)s::text[])"
        " AND updated_at < now() - interval '1 day') n"
        " WHERE t.session_id = %(session)s AND t.dir = n.dir AND t.commit_sha = n.commit_sha"
        " AND t.updated_at < now() - interval '1 day'",
        {"session": session_id, "dirs": dirs},
    )
    return cur.rowcount


async def prune(conn: AsyncConnection[Any]) -> int:
    """One batch of rows untouched for `KEEP_DAYS` days of sessions that ended (`records.FINAL`) or that this runner
    no longer has (in the transaction of the daemon's retention). A session that has not ended keeps its rows however
    long it is idle or suspended: its reference is never pruned."""
    cur = await conn.execute(
        "DELETE FROM runner.git_tree WHERE ctid IN (SELECT tree.ctid FROM runner.git_tree tree"
        " WHERE tree.updated_at < now() - make_interval(days => %s) AND NOT EXISTS (SELECT 1 FROM runner.session s"
        " WHERE s.id = tree.session_id AND s.state <> ALL(%s)) LIMIT %s)",
        (KEEP_DAYS, sorted(records.FINAL), PRUNE_BATCH),
    )
    return cur.rowcount
