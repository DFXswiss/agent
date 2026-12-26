"""The plain tar of a repository at a commit, in the scratch directory of the operation that reads it.

`github.checkout` and `github.merge_base` each read whole commits as GitHub's tarball. `plain(github, repo, sha, into)`
downloads it and writes the plain tar of the commit (`tarsafe.repack`: regular files and directories, no top directory,
the checks of an untrusted archive) to `into`, a path in the operation's scratch directory, which goes with the
operation (`snapshot.remove`).

Nothing of it stays on the device: a runner device only hosts Lima VMs and looks the same after every one of them
(KONZEPT E-96), so no archive is kept for a later operation. Until 2026-12-26 the runner kept up to 8 GiB of them in
`<runner home>/github-archives` (HOT-52); every daemon start removes that directory (`lifecycle.prepare_home`). The
price is one request against the account's quota and one download for each read of a commit.

All file work runs outside the event loop's thread (`bulkio`, HOT-49): the download is written through a
`bulkio.FileSink`, the rewrite runs in the pool.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from agent_runner import bulkio
from agent_runner.github import snapshot, tarsafe
from agent_runner.github.client import GitHubClient
from agent_runner.operations.rules import CHECKOUT_LIMITS

ARCHIVE_LIMIT = CHECKOUT_LIMITS["archive_bytes"]
CONTENT_LIMITS = tarsafe.Limits(max_bytes=ARCHIVE_LIMIT, max_entries=100_000)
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
    if plain.stat().st_size > ARCHIVE_LIMIT:
        raise snapshot.TooLarge
    return stats


async def plain(github: GitHubClient, repo: str, sha: str, into: Path) -> Archive:
    """The plain tar of `sha` at `into` (module docstring)."""
    packed = into.with_name(f"{into.name}.gz")
    async with bulkio.FileSink(packed) as sink:
        bounded = snapshot.BoundedSink(sink, ARCHIVE_LIMIT)
        await github.download(f"/repos/{repo}/tarball/{sha}", bounded.write, max_bytes=sys.maxsize)
    return Archive(into, await bulkio.run(_repack, packed, into))
