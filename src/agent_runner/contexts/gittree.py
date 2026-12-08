"""What of a session's repository directories is already in git (HOT-37, ADR-111 section 1; runner migration
`0043_git_tree`).

The workspace holds repositories as plain trees (`github.checkout` imports a commit without `.git`), and every change
reaches GitHub through `github.commit` and `github.push`. The runner therefore knows, per repository directory, which
commit the files came from and which blob each path had there:

- `record_checkout`: the imported commit (`pushed`: GitHub has it under the ref it was resolved from); the earlier
  rows of the directory go (the directory was replaced).
- `record_commit`: a commit made from the directory, its tree = the parent's row with the commit's entries applied
  (only when the parent's tree is known); `pushed` false - the object is on GitHub, no branch names it yet.
- `record_push`: the pushed commit becomes the directory's base, with its branch.
- `bases`: the newest pushed row of every directory of a session (the base a checkpoint leaves out); `adopt` writes
  bases for a restored session (`agent_runner.contexts.restore`), `prune` drops rows untouched for `KEEP_DAYS`.

Paths are relative to the repository directory; `files` is stored as gzip of canonical JSON.
"""

from __future__ import annotations

import gzip
import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

KEEP_DAYS = 30
PRUNE_BATCH = 500


@dataclass(frozen=True)
class Base:
    """A repository directory of the workspace at a commit: `files` maps each path to its blob SHA."""

    dir: str
    repo: str
    commit: str
    branch: str | None
    files: Mapping[str, str]


def encode(files: Mapping[str, str]) -> bytes:
    return gzip.compress(json.dumps(dict(sorted(files.items())), separators=(",", ":")).encode(), mtime=0)


def decode(data: bytes) -> dict[str, str]:
    found: Any = json.loads(gzip.decompress(bytes(data)))
    if not isinstance(found, dict) or not all(
        isinstance(key, str) and isinstance(value, str) for key, value in found.items()
    ):
        raise ValueError("git tree")
    return found


async def _insert(conn: AsyncConnection[Any], session_id: str, base: Base, *, pushed: bool) -> None:
    await conn.execute(
        "INSERT INTO runner.git_tree (session_id, dir, commit_sha, repo, branch, files, pushed)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (session_id, dir, commit_sha) DO UPDATE SET"
        " repo = EXCLUDED.repo, branch = COALESCE(EXCLUDED.branch, runner.git_tree.branch), files = EXCLUDED.files,"
        " pushed = runner.git_tree.pushed OR EXCLUDED.pushed, updated_at = now()",
        (session_id, base.dir, base.commit, base.repo, base.branch, encode(base.files), pushed),
    )


async def record_checkout(conn: AsyncConnection[Any], session_id: str, base: Base) -> None:
    """The directory was replaced by the files of `base.commit` (`github.checkout`)."""
    await conn.execute("DELETE FROM runner.git_tree WHERE session_id = %s AND dir = %s", (session_id, base.dir))
    await _insert(conn, session_id, base, pushed=True)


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
) -> bool:
    """A commit of the directory (`github.commit`); False when the parent's tree is unknown (nothing recorded)."""
    cur = await conn.execute(
        "SELECT files FROM runner.git_tree WHERE session_id = %s AND dir = %s AND commit_sha = %s",
        (session_id, directory, parent),
    )
    row = await cur.fetchone()
    if row is None:
        return False
    files = decode(row[0])
    for entry in entries:
        path, sha = str(entry["path"]), entry.get("sha")
        if sha is None:
            files.pop(path, None)
        elif entry.get("type", "blob") == "blob":
            files[path] = str(sha)
    await _insert(conn, session_id, Base(directory, repo, commit, branch, files), pushed=False)
    return True


async def record_push(conn: AsyncConnection[Any], session_id: str, branch: str, commit: str) -> int:
    """The commit reached the branch (`github.push`): it is the base of its directory from now on."""
    cur = await conn.execute(
        "UPDATE runner.git_tree SET pushed = true, branch = %s, updated_at = now()"
        " WHERE session_id = %s AND commit_sha = %s",
        (branch, session_id, commit),
    )
    return cur.rowcount


async def bases(conn: AsyncConnection[Any], session_id: str) -> list[Base]:
    """The newest pushed row of every directory of the session, by directory."""
    cur = await conn.execute(
        "SELECT DISTINCT ON (dir) dir, repo, commit_sha, branch, files FROM runner.git_tree"
        " WHERE session_id = %s AND pushed ORDER BY dir, updated_at DESC, commit_sha",
        (session_id,),
    )
    return [Base(row[0], row[1], row[2], row[3], decode(row[4])) for row in await cur.fetchall()]


async def record_blobs(conn: AsyncConnection[Any], task_id: str, found: Iterable[Base]) -> None:
    """Note that the task's checkpoint leaves out the blobs of `found` (`runner.context_blob_use`, before the reduction
    puts them into the blob store): the wipe of another task keeps them (ADR-776 section 4)."""
    shas = sorted({sha for base in found for sha in base.files.values()})
    await conn.execute(
        "INSERT INTO runner.context_blob_use (sha, task_id) SELECT unnest(%s::text[]), %s::uuid ON CONFLICT DO NOTHING",
        (shas, task_id),
    )


async def adopt(conn: AsyncConnection[Any], session_id: str, found: Iterable[Base]) -> None:
    """The bases of a restored session (the ones its checkpoint names)."""
    for base in found:
        await record_checkout(conn, session_id, base)


async def prune(conn: AsyncConnection[Any]) -> int:
    """One batch of rows untouched for `KEEP_DAYS` days (in the transaction of the daemon's retention)."""
    cur = await conn.execute(
        "DELETE FROM runner.git_tree WHERE ctid IN (SELECT ctid FROM runner.git_tree"
        " WHERE updated_at < now() - make_interval(days => %s) LIMIT %s)",
        (KEEP_DAYS, PRUNE_BATCH),
    )
    return cur.rowcount
