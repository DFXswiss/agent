"""Repository archives of a commit, downloaded once and kept on the runner's disk (HOT-52).

`github.checkout`, `github.merge_base` and the branch keeper each read whole commits as GitHub's tarball. A commit
never changes, and on 2026-12-01 most of the 535 checkouts of one hour and every merge of develop read the same few
commits (the tip of develop) again - each one a request against the account's quota and a download of the whole
repository.

`plain(context, github, repo, sha, into)` puts the plain tar of the commit (`tarsafe.repack`: regular files and
directories, no top directory, the checks of an untrusted archive) at `into`, a path in the operation's scratch
directory, as a hard link of the kept file (so trimming the cache never removes a file in use). It downloads and
rewrites the tarball only when no kept file exists for the same key of the client's kept answers, repository and
commit - the key is a digest of `GitHubClient.cache_key` (the token's digest, or for a GitHub App's installation token
the key every token of the same App, installation, repository and permission set shares, `quota.installation_key`,
ADR-809 section 1), the repository in lower case and the SHA, so an archive is only ever given to a credential GitHub
gives that commit to. The key also names the format of the plain tar (`FORMAT`), so a kept file written before
executable bits were kept (HOT-62) is never taken again. One download per key runs at a time; the others wait for it
and then take the kept file.

The kept files live in `<runner home>/github-archives` (`root`), at most `CACHE_BYTES` together; the least recently
used go first (`trim`). Each task that takes one is recorded (`record_use`, `runner.github_archive_use`): the wipe of a
closed task removes the archives no other task used (ADR-776 section 4). All file work runs outside the event loop's
thread (`bulkio`, HOT-49): the download is written through a `bulkio.FileSink`, the rewrite, the link and the trim run
in the pool.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from agent_runner import bulkio
from agent_runner.github import snapshot, tarsafe
from agent_runner.github.client import GitHubClient
from agent_runner.operations.rules import CHECKOUT_LIMITS
from agent_runner.orgs.db import session as store_session

ARCHIVE_LIMIT = CHECKOUT_LIMITS["archive_bytes"]
CONTENT_LIMITS = tarsafe.Limits(max_bytes=ARCHIVE_LIMIT, max_entries=100_000)
CACHE_BYTES = 8 * 1024 * 1024 * 1024
DIRECTORY = "github-archives"
LOCKS = "github_archive_locks"
STATS = "github_archive_stats"


@dataclass(frozen=True)
class Archive:
    path: Path
    stats: tarsafe.Stats
    cached: bool
    """Taken from the kept file: no request and no download."""


def root(context: Any) -> Path:
    """`<runner home>/github-archives`: next to `tmp` (the same file system, so a kept file can be linked into a
    scratch directory), and not emptied at a daemon start - a commit never changes."""
    return Path(context.config.tmp_dir).parent / DIRECTORY


FORMAT = "modes"
"""The format of the kept plain tars, part of their key: `modes` since HOT-62 (executable files `0700`); a kept file
of the former format (every file `0600`) is never taken again and leaves with the trim."""


def name_of(github: GitHubClient, repo: str, sha: str) -> str:
    seed = f"{FORMAT}\0{github.cache_key}\0{repo.lower()}\0{sha}"
    return hashlib.sha256(seed.encode("utf-8")).hexdigest()


def _lock(context: Any, name: str) -> asyncio.Lock:
    locks: dict[str, asyncio.Lock] | None = getattr(context, LOCKS, None)
    if locks is None:
        locks = {}
        setattr(context, LOCKS, locks)
    return locks.setdefault(name, asyncio.Lock())


def _stats(context: Any) -> dict[str, tarsafe.Stats]:
    found: dict[str, tarsafe.Stats] | None = getattr(context, STATS, None)
    if found is None:
        found = {}
        setattr(context, STATS, found)
    return found


def _take(kept: Path, into: Path) -> bool:
    """Link the kept file to `into` and mark it used; False when there is none. A kept file over `ARCHIVE_LIMIT` is
    `TooLarge`, as its download would be."""
    try:
        os.utime(kept)
        if kept.stat().st_size > ARCHIVE_LIMIT:
            raise snapshot.TooLarge
        into.unlink(missing_ok=True)
        os.link(kept, into)
    except FileNotFoundError:
        return False
    return True


def _repack(packed: Path, plain: Path) -> tarsafe.Stats:
    with packed.open("rb") as source, plain.open("wb") as target:
        stats = tarsafe.repack(source, target, limits=CONTENT_LIMITS)
    packed.unlink()
    if plain.stat().st_size > ARCHIVE_LIMIT:
        raise snapshot.TooLarge
    return stats


def trim(directory: Path, limit: int) -> int:
    """Remove the least recently used kept files until at most `limit` bytes remain; the number removed."""
    found = []
    for path in directory.glob("*.tar"):
        try:
            info = path.stat()
        except FileNotFoundError:
            continue
        found.append((info.st_mtime, info.st_size, path))
    total, removed = sum(size for _, size, _ in found), 0
    for _, size, path in sorted(found, key=lambda item: item[0]):
        if total <= limit:
            break
        path.unlink(missing_ok=True)
        total -= size
        removed += 1
    return removed


async def record_use(context: Any, name: str, task_id: str) -> None:
    """Note that the task used the kept archive `name` (`runner.github_archive_use`): the wipe of another task keeps it,
    the task's own wipe removes it when no other task used it (ADR-776 section 4)."""
    async with store_session(context.pool) as conn:
        await conn.execute(
            "INSERT INTO runner.github_archive_use (name, task_id) VALUES (%s, %s) ON CONFLICT DO NOTHING",
            (name, task_id),
        )


async def plain(
    context: Any, github: GitHubClient, repo: str, sha: str, into: Path, *, task_id: str | None = None
) -> Archive:
    """The plain tar of `sha` at `into` (module docstring); `task_id` the task it is for (`record_use`, before it is
    taken: a wipe that removes it meanwhile leaves the link at `into`)."""
    directory = root(context)
    name = name_of(github, repo, sha)
    kept = directory / f"{name}.tar"
    if task_id is not None:
        await record_use(context, name, task_id)
    async with _lock(context, name):
        if await bulkio.run(_take, kept, into):
            return Archive(into, _stats(context).get(name, tarsafe.Stats()), True)
        await bulkio.run(directory.mkdir, mode=0o700, parents=True, exist_ok=True)
        work = Path(await bulkio.run(tempfile.mkdtemp, dir=directory))
        try:
            packed = work / "archive.tar.gz"
            async with bulkio.FileSink(packed) as sink:
                bounded = snapshot.BoundedSink(sink, ARCHIVE_LIMIT)
                await github.download(f"/repos/{repo}/tarball/{sha}", bounded.write, max_bytes=sys.maxsize)
            stats = await bulkio.run(_repack, packed, work / "plain.tar")
            await bulkio.run(os.replace, work / "plain.tar", kept)
        finally:
            await bulkio.run(shutil.rmtree, work, ignore_errors=True)
        _stats(context)[name] = stats
        await bulkio.run(trim, directory, CACHE_BYTES)
        if not await bulkio.run(_take, kept, into):  # trimmed at once: only when the limit is below one archive
            raise snapshot.TooLarge
        return Archive(into, stats, False)
