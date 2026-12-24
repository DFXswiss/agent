"""The stored preparation of a merge commit and the workspace digests (ADR-084 section 4; runner migration
`0027_merge_prep`).

**Preparation** (`runner.merge_prep`, one row per session and repository in lower case): written by `github.merge_base`
after the import (`save`, replacing an earlier row), read by `github.commit` (`latest`), marked `committed` with the
merge commit (`committed`) and `pushed` by the push of that commit (`pushed`). A later `github.checkout` of the
repository in the session removes it (`end`): the workspace was replaced. A normal commit is refused while the
session's row of the repository is `pending` or `committed` (`github.commit`). The merge commit and its push act with
the GitHub identity the preparation was made with (`acted`, read by `identity.resolve`).

**Workspace digest** (`runner.workspace_state`): SHA-256 over the sorted `path\\0blob\\n` lines of the regular files
(without protected names and without build artefacts the tree does not track, `digest`) the runner last imported
into a repository directory of the session (`github.checkout`, `github.merge_base`) or committed from it (the
snapshot of a **succeeded** `github.commit`, with its commit SHA: a committed but unpushed state is only clean while
the branch head contains that commit). The workspace protection of `github.merge_base` compares a fresh export with
it. Where the directory holds git's modes (`checkout.modes_kept`, HOT-62) the lines of executable files carry `+x`,
both in the remembered digest and in the fresh one.

`prune` (daemon task `retention`): rows older than `KEEP_DAYS` days.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Collection, Container, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from psycopg import AsyncConnection

from agent_runner.github import artefacts, tarsafe

KEEP_DAYS = 7
PRUNE_BATCH = 500
PENDING, COMMITTED, PUSHED = "pending", "committed", "pushed"
Entry = list[str] | None
"""A tree entry `[mode, sha]` as JSON, or None for an absent path."""


@dataclass(frozen=True)
class Prep:
    id: str
    session_id: str
    repo: str
    number: int
    branch: str
    head_sha: str
    base_sha: str
    merge_base_sha: str
    changed: dict[str, Entry]
    conflicts: dict[str, str]
    sides: dict[str, dict[str, Entry]]
    markers: dict[str, list[str]]
    state: str
    commit_sha: str | None


COLUMNS = (
    "id::text, session_id::text, repo, number, branch, head_sha, base_sha, merge_base_sha, changed, conflicts, sides,"
    " markers, state, commit_sha"
)


def digest(
    files: Iterable[tuple[str, str]], tracked: Container[str] = (), executable: Collection[str] = frozenset()
) -> str:
    """The workspace digest of `(path, blob)` pairs. Protected names are left out, and so is every build artefact that
    `tracked` (the paths of the tree the state is compared with) does not hold: test runs in the work VM leave
    `__pycache__` and the like in the workspace, which make no state dirty (HOT-43), while an artefact the tree tracks
    stays a normal file - its change or deletion is a change (`artefacts`, ADR-352 §1; review of HOT-43). The paths of
    `executable` carry the mark `+x` after their blob (HOT-62): a directory that holds git's modes is remembered with
    them, so a `chmod` not committed is a change; without executable paths the digest is the content-only one."""
    lines = sorted(
        f"{path}\0{blob}{'+x' if path in executable else ''}\n"
        for path, blob in files
        if not tarsafe.protected(path) and (path in tracked or not artefacts.artefact(path))
    )
    return hashlib.sha256("".join(lines).encode()).hexdigest()


def tracked_artefacts(paths: Iterable[str], tracked: Container[str]) -> tuple[str, ...]:
    """The artefacts of `paths` that `tracked` holds (what a remembered state keeps of them, `Known.artefacts`)."""
    return tuple(sorted(p for p in paths if p in tracked and artefacts.artefact(p) and not tarsafe.protected(p)))


def known_of(
    files: Mapping[str, str],
    commit: str | None = None,
    branch: str | None = None,
    executable: Collection[str] = frozenset(),
) -> Known:
    """The remembered state of a directory that holds exactly the files of a tree (`path -> blob`: a checkout, a
    merge): every artefact among them is tracked by that tree; `executable` as for `digest`."""
    return Known(digest(files.items(), files, executable), commit, branch, tracked_artefacts(files, files))


def matches(files: Mapping[str, str], known: Known, executable: Collection[str] = frozenset()) -> bool:
    """The exported files are the remembered state (its tracked artefacts count, other artefacts do not)."""
    return digest(files.items(), set(known.artefacts), executable) == known.digest


async def save(conn: AsyncConnection[Any], prep: Prep) -> None:
    async with conn.transaction():
        await _replace(conn, prep)


async def _replace(conn: AsyncConnection[Any], prep: Prep) -> None:
    await conn.execute(
        "DELETE FROM runner.merge_prep WHERE session_id = %s AND repo = %s", (prep.session_id, prep.repo.lower())
    )
    await conn.execute(
        "INSERT INTO runner.merge_prep (id, session_id, repo, number, branch, head_sha, base_sha, merge_base_sha,"
        " changed, conflicts, sides, markers, state) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            prep.id,
            prep.session_id,
            prep.repo.lower(),
            prep.number,
            prep.branch,
            prep.head_sha,
            prep.base_sha,
            prep.merge_base_sha,
            json.dumps(prep.changed),
            json.dumps(prep.conflicts),
            json.dumps(prep.sides),
            json.dumps(prep.markers),
            PENDING,
        ),
    )


def _row(row: Any) -> Prep:
    return Prep(*row)


async def latest(conn: AsyncConnection[Any], session_id: str, repo: str) -> Prep | None:
    cur = await conn.execute(
        f"SELECT {COLUMNS} FROM runner.merge_prep WHERE session_id = %s AND repo = %s", (session_id, repo.lower())
    )
    row = await cur.fetchone()
    return None if row is None else _row(row)


async def acted(
    conn: AsyncConnection[Any], session_id: str, repo: str, *, branch: str, commit_sha: str | None
) -> str | None:
    """The GitHub identity the session's preparation of `repo` for `branch` was made with: of the pending one
    (`commit_sha` None, its merge commit) or of the one whose merge commit is `commit_sha` (its push); None without
    such a preparation. It stands in the pre-check data of the `github.merge_base` that wrote the row (the row's ID is
    that operation's)."""
    cur = await conn.execute(
        "SELECT o.checked->'data'->>'github_identity' FROM runner.merge_prep p"
        " JOIN runner.operation o ON o.id = p.id"
        " WHERE p.session_id = %s AND p.repo = %s AND p.branch = %s"
        " AND CASE WHEN %s::text IS NULL THEN p.state = %s ELSE p.commit_sha = %s END",
        (session_id, repo.lower(), branch, commit_sha, PENDING, commit_sha),
    )
    row = await cur.fetchone()
    return None if row is None or row[0] is None else str(row[0])


async def in_repository(conn: AsyncConnection[Any], prep_id: str) -> bool:
    """The preparation's head is a branch of the repository itself, not of a fork (the pre-check data of its
    `github.merge_base`, `fork`); False when that operation is not known here."""
    cur = await conn.execute(
        "SELECT checked->'data'->>'fork' IS NULL FROM runner.operation WHERE id = %s AND checked IS NOT NULL",
        (prep_id,),
    )
    row = await cur.fetchone()
    return row is not None and row[0] is True


async def committed(conn: AsyncConnection[Any], prep_id: str, commit_sha: str) -> None:
    await conn.execute(
        "UPDATE runner.merge_prep SET state = %s, commit_sha = %s WHERE id = %s AND state = %s",
        (COMMITTED, commit_sha, prep_id, PENDING),
    )


async def pushed(conn: AsyncConnection[Any], session_id: str, branch: str, commit_sha: str) -> None:
    """The merge commit reached the pull request's own branch (a push to another branch changes nothing)."""
    await conn.execute(
        "UPDATE runner.merge_prep SET state = %s WHERE session_id = %s AND branch = %s AND commit_sha = %s"
        " AND state = %s",
        (PUSHED, session_id, branch, commit_sha, COMMITTED),
    )


async def end(conn: AsyncConnection[Any], session_id: str, repo: str) -> None:
    await conn.execute("DELETE FROM runner.merge_prep WHERE session_id = %s AND repo = %s", (session_id, repo.lower()))


@dataclass(frozen=True)
class Known:
    """A remembered state of a repository directory: an import (`commit` None) or a committed snapshot; `artefacts`
    are the build artefacts its tree tracks (runner migration `0057_keeper_merging`; a row of before has none)."""

    digest: str
    commit: str | None = None
    branch: str | None = None
    artefacts: tuple[str, ...] = ()


async def remember(conn: AsyncConnection[Any], session_id: str, directory: str, known: Known) -> None:
    await conn.execute(
        "INSERT INTO runner.workspace_state (session_id, dir, digest, commit_sha, branch, artefacts)"
        " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (session_id, dir) DO UPDATE SET digest = EXCLUDED.digest,"
        " commit_sha = EXCLUDED.commit_sha, branch = EXCLUDED.branch, artefacts = EXCLUDED.artefacts,"
        " updated_at = now()",
        (session_id, directory, known.digest, known.commit, known.branch, json.dumps(list(known.artefacts))),
    )


async def remembered(conn: AsyncConnection[Any], session_id: str, directory: str) -> Known | None:
    cur = await conn.execute(
        "SELECT digest, commit_sha, branch, artefacts FROM runner.workspace_state WHERE session_id = %s AND dir = %s",
        (session_id, directory),
    )
    row = await cur.fetchone()
    return None if row is None else Known(row[0], row[1], row[2], tuple(row[3]))


async def prune(conn: AsyncConnection[Any]) -> int:
    """One batch of rows older than `KEEP_DAYS` days of both tables (in the transaction of `retention`)."""
    total = 0
    for table, column in (("merge_prep", "created_at"), ("workspace_state", "updated_at")):
        cur = await conn.execute(
            f"DELETE FROM runner.{table} WHERE ctid IN (SELECT ctid FROM runner.{table}"
            f" WHERE {column} < now() - make_interval(days => %s) LIMIT %s)",
            (KEEP_DAYS, PRUNE_BATCH),
        )
        total += cur.rowcount
    return total
