"""The plain tar of a repository at a commit, in the scratch directory of the operation that reads it.

`github.checkout` and `github.merge_base` each read whole commits. `plain(github, repo, sha, into)` writes the plain tar
of the commit - regular files and directories, no top directory, files `0600`, executable ones `0700`, no protected
name, the form of `tarsafe.repack` - to `into`, a path in the operation's scratch directory, which goes with the
operation (`snapshot.remove`).

The commit comes over the Git protocol (ADR-370 addendum of 2026-12-26, "Git data travels over the Git protocol"): one
fetch of the commit alone with its trees and contents (`gitwire.fetch_request`, depth 1), which GitHub does not count.
The answer is untrusted. Its framing and checksum are read first (`gitwire.unframed`); then every object is taken under
the ID its content has (`gitwire.entries`), so a file is exactly the content the commit's trees name; its path is
checked as a member of an archive is (`tarsafe.safe_path`), links are skipped and a submodule is an empty directory, as
in GitHub's archive. The listing of the commit is kept for the next operation (`gitdata.keep_listing`). One difference
to GitHub's archive: a file the repository's `.gitattributes` leaves out of archives (`export-ignore`) is there, as it
is in a clone, and none is rewritten (`export-subst`).

With `mirror` the same fetch asks the Git mirror of the local network first (`gitmirror`, ADR-4717): its answer gets
exactly these checks, and whatever is wrong with it leads to the fetch from GitHub.

Where the protocol does not give the commit, GitHub's tarball is downloaded and rewritten (`tarsafe.repack`, the checks
of an untrusted archive): one request against the account's quota, whose refusal is the one the session sees.

Nothing of it stays on the device: a runner device only hosts Lima VMs and looks the same after every one of them
(KONZEPT E-96), so no archive is kept for a later operation. Until 2026-12-26 the runner kept up to 8 GiB of them in
`<runner home>/github-archives` (HOT-52); every daemon start removes that directory (`lifecycle.prepare_home`).

All file work runs outside the event loop's thread (`bulkio`, HOT-49): the download is written through a
`bulkio.FileSink`, the rewrite runs in the pool.
"""

from __future__ import annotations

import io
import sys
import tarfile
from dataclasses import dataclass
from pathlib import Path

from agent_runner import bulkio
from agent_runner.github import gitdata, gitmirror, gitobj, gitwire, quota, snapshot, tarsafe
from agent_runner.github.client import GitHubClient
from agent_runner.operations.rules import CHECKOUT_LIMITS

ARCHIVE_LIMIT = CHECKOUT_LIMITS["archive_bytes"]
CONTENT_LIMITS = tarsafe.Limits(max_bytes=ARCHIVE_LIMIT, max_entries=100_000)
UNPACKED_LIMIT = 2 * ARCHIVE_LIMIT
"""The most bytes the objects and deltas of a commit's pack may unpack to."""
FORMER_DIRECTORY = "github-archives"
"""Where the runner kept archives until 2026-12-26 (module docstring), below its home."""


@dataclass(frozen=True)
class Archive:
    path: Path
    stats: tarsafe.Stats


def _repack(packed: Path, plain: Path) -> tarsafe.Stats:
    with packed.open("rb") as source, plain.open("wb") as target:
        stats = tarsafe.repack(source, target, limits=CONTENT_LIMITS)
    packed.unlink()
    _within(plain)
    return stats


def _laid(answer: Path, plain: Path, commit: str) -> tuple[tarsafe.Stats, quota.Commit, bytes]:
    """Write the plain tar of `commit` from the fetch `answer` to `plain`: the counts, the commit and its listing."""
    fmt, packed = gitobj.object_format(commit), answer.with_suffix(".pack")
    try:
        with answer.open("rb") as raw, packed.open("wb") as whole:
            gitwire.unframed(raw, whole, fmt)
        answer.unlink()
        pack = gitwire.mapped(packed)
    finally:
        packed.unlink()
    found, items = gitdata.laid_out(pack, commit, limit=UNPACKED_LIMIT)
    stats = tarsafe.Stats()
    wanted: dict[str, list[tuple[str, bool]]] = {}
    with plain.open("wb") as target, tarfile.open(fileobj=target, mode="w|", format=tarfile.PAX_FORMAT) as out:
        for item in items:
            path, mode = tarsafe.safe_path(item["path"]), item["mode"]
            if path is None or mode == gitobj.LINK_MODE or tarsafe.protected(path):
                stats.skipped += 1
            elif item["type"] == "blob":
                wanted.setdefault(item["sha"], []).append((path, mode == gitobj.EXEC_MODE))
            else:
                stats.dirs += 1
                out.addfile(tarsafe.member_info(path, "dir", 0))
        for sha, _kind, content in gitwire.entries(pack, fmt, limit=UNPACKED_LIMIT):
            for path, executable in wanted.pop(sha, ()):
                stats.files += 1
                stats.bytes += len(content)
                if stats.bytes > CONTENT_LIMITS.max_bytes:
                    raise tarsafe.UnsafeArchive("size_exceeded")
                out.addfile(tarsafe.member_info(path, "file", len(content), executable=executable), io.BytesIO(content))
    if wanted:
        raise gitwire.WireInvalid("a content of the commit is not in the pack")
    _within(plain)
    return stats, found, gitdata.listing_body(commit, items)


def _within(plain: Path) -> None:
    if plain.stat().st_size > ARCHIVE_LIMIT:
        raise snapshot.TooLarge


async def _fetched(github: GitHubClient, repo: str, sha: str, into: Path) -> Archive | None:
    """The plain tar of `sha` over the Git protocol; None when it does not give the commit, whatever the reason.
    Also for a content beyond the limits: GitHub's archive leaves out the files with `export-ignore`, so it may fit."""
    from agent_runner.github.client import GitHubError, note_kept  # noqa: PLC0415 - the client imports `objects`

    answer = into.with_name(f"{into.name}.answer")
    try:
        async with bulkio.FileSink(answer) as sink:
            bounded = snapshot.BoundedSink(sink, ARCHIVE_LIMIT)
            with note_kept():
                await github.upload_pack(repo, gitwire.fetch_request([sha], depth=1), bounded.write)
        stats, commit, listing = await bulkio.run(_laid, answer, into, sha)
    except (GitHubError, gitwire.WireInvalid, gitwire.FetchRefused, snapshot.TooLarge, tarsafe.UnsafeArchive):
        return None
    finally:
        await bulkio.run(answer.unlink, missing_ok=True)
    return await _told(github, repo, sha, into, (stats, commit, listing))


async def _told(
    github: GitHubClient, repo: str, sha: str, into: Path, laid: tuple[tarsafe.Stats, quota.Commit, bytes]
) -> Archive:
    """The archive `_laid` wrote to `into`; what it says of the commit answers later questions."""
    stats, commit, listing = laid
    gitdata.learned(github, repo, {sha: commit})
    await gitdata.keep_listing(github, repo, sha, listing)
    return Archive(into, stats)


async def _mirrored(github: GitHubClient, repo: str, sha: str, into: Path, mirror: gitmirror.Reads) -> Archive | None:
    """The plain tar of `sha` from the Git mirror, with the checks of GitHub's answer; None when it does not give it."""
    answer = into.with_name(f"{into.name}.answer")
    body = gitwire.fetch_request([sha], depth=1)
    laid = await mirror.read(repo, body, answer, lambda: _laid(answer, into, sha), limit=ARCHIVE_LIMIT)
    if laid is None:
        await bulkio.run(into.unlink, missing_ok=True)
        return None
    return await _told(github, repo, sha, into, laid)


async def plain(
    github: GitHubClient, repo: str, sha: str, into: Path, *, mirror: gitmirror.Reads | None = None
) -> Archive:
    """The plain tar of `sha` at `into` (module docstring)."""
    fetched = None if mirror is None else await _mirrored(github, repo, sha, into, mirror)
    if fetched is None:
        fetched = await _fetched(github, repo, sha, into)
    if fetched is not None:
        return fetched
    packed = into.with_name(f"{into.name}.gz")
    async with bulkio.FileSink(packed) as sink:
        bounded = snapshot.BoundedSink(sink, ARCHIVE_LIMIT)
        await github.download(f"/repos/{repo}/tarball/{sha}", bounded.write, max_bytes=sys.maxsize)
    return Archive(into, await bulkio.run(_repack, packed, into))
