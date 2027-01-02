"""`github.checkout` (05-runner.md section 12.1, 03-api.md section 9, ADR-015): the repository at a commit into the
session workspace, without the `git` binary and without running anything of the repository.

Pre-check (before the dedupe tag): `GET /repos/{r}` (access, and the default branch when `ref` is absent), then the
ref - branch, tag or (short) SHA - is resolved with `GET /repos/{r}/commits/{ref}` (`404`/`422` -> `not_found`), a
full SHA GitHub named as a commit of the repository before without a request (`objects.commit_sha`). The
resolved SHA is the dedupe field `ref` and the executor's commit. The data also notes whether the session's guest keeps
file modes (`modes`, `guest_features.FILE_MODES`, HOT-62): only then does the imported directory hold git's modes.

Executor: the plain tar of the commit from `archives.plain` (into the operation's scratch directory, kept for no later
operation): `GET /repos/{r}/tarball/{sha}` (one redirect to the
codeload host, without the token) streamed to disk, at most `ARCHIVE_LIMIT` (512 MiB, `size_exceeded`, counted by the
writer so the client's own bound never hides the code); `tarsafe.repack` reads it as an untrusted archive (regular files
and directories only - links and devices are skipped, absolute, `..` and `.git` paths refuse the archive with
`path_invalid`, at most 100 000 members and 512 MiB of content) and writes a plain tar without the top directory;
`files/import?dir=repos/<owner>/<name>&replace=true` puts it into the workspace (the guest checks everything again,
ATK-40). The plain tar is streamed from its scratch file in `CHUNK` pieces, so a checkout never holds the archive in the
runner's memory (decisions KOR-03, AUD-01 A-27). The directory uses the repository name in lower case, as the allow-list
does, so `github.commit` finds it whatever case the session writes. The scratch directory is made and removed outside
the event loop's thread (HOT-52, `bulkio`). A file whose owner may execute it (git's `100755`) is `0700` in the plain
tar, so the guest's import keeps that bit (HOT-62).

Result `{repo, commit_sha, dir, files, bytes, source, mirror_fallback?}` (the guest's counts; the last two say whether
the commit came from the Git mirror or from GitHub, `gitmirror.Reads.result`, ADR-4717). The base SHA per (session,
repository) that `github.commit` needs when its branch does not exist yet is this stored result (`base_sha`), so it
survives restarts without a table of its own; so is whether the directory holds git's modes (`modes_kept`, HOT-62): the
`modes` of the latest succeeded `github.checkout` or `github.merge_base` (with an import) of the repository in the
session.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any, BinaryIO, cast

from agent_runner import bulkio, sealfile
from agent_runner.contexts import gittree
from agent_runner.github import access, archives, gitmirror, gitobj, merge_prep, objects, ops, snapshot, tarsafe
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.operations.extensions import (
    CheckFailed,
    OperationContext,
    OperationFailed,
    PrecheckRequest,
    PrecheckResult,
)
from agent_runner.operations.rules import branch_valid
from agent_runner.orgs.db import session as store_session
from agent_runner.subagents import guest_features

ARCHIVE_LIMIT = archives.ARCHIVE_LIMIT
CONTENT_LIMITS = archives.CONTENT_LIMITS
TOO_LARGE = "The repository archive is larger than 512 MiB."
CHUNK = 1024 * 1024


def directory(repo: str) -> str:
    """The workspace directory of a repository: `repos/<owner>/<name>` in lower case (KOR-10, AUD-02 NB-04). GitHub
    names are case-insensitive and so are the allow-list and the dedupe of the runner, so every spelling of one
    repository shares one directory; the checkout result names it (`dir`), and `github.commit` exports it."""
    return f"repos/{repo.lower()}"


async def check(request: PrecheckRequest) -> PrecheckResult:
    repo = str(request.params["repo"])
    async with access.client(request) as github:
        info = await access.repository(github, repo)
        ref = request.params.get("ref")
        if ref is None:
            ref = info.get("default_branch")
            if not branch_valid(ref):
                raise ops.invalid()
        try:
            sha = await objects.commit_sha(github, repo, str(ref))
        except GitHubError as error:
            if error.kind in ("not_found", "unprocessable"):
                raise CheckFailed("not_found", message="The ref does not exist in the repository.") from None
            raise
    modes = await keeps_modes(request)
    return PrecheckResult(dedupe={"ref": sha}, data={"commit_sha": sha, "modes": modes})


async def keeps_modes(request: PrecheckRequest) -> bool:
    """Whether the guest of the session's VM keeps the execute bit of an import (`guest_features.FILE_MODES`)."""
    async with store_session(request.context.pool) as conn:
        return await guest_features.current_guest(conn, request.session.vm_id, guest_features.FILE_MODES)


async def modes_kept(conn: Any, session_id: str, repo: str) -> bool:
    """Whether the repository directory holds git's modes (module docstring, HOT-62): the latest succeeded import of it
    by the platform in the session - `github.checkout`, or `github.merge_base` that was not up to date - noted `modes`.
    A directory the platform never imported, or one imported before HOT-62, does not."""
    cur = await conn.execute(
        "SELECT checked->'data'->>'modes' FROM runner.operation WHERE session_id = %s"
        " AND type IN ('github.checkout', 'github.merge_base') AND state = 'succeeded'"
        " AND lower(params->>'repo') = lower(%s)"
        " AND coalesce(checked->'data'->>'up_to_date', 'false') <> 'true'"
        " ORDER BY created_at DESC, id DESC LIMIT 1",
        (session_id, repo),
    )
    row = await cur.fetchone()
    return row is not None and row[0] == "true"


async def base_sha(conn: Any, session_id: str, repo: str) -> str | None:
    """The commit of the latest succeeded checkout of `repo` in the session (the base of a new branch)."""
    cur = await conn.execute(
        "SELECT result->>'commit_sha' FROM runner.operation WHERE session_id = %s AND type = 'github.checkout'"
        " AND state = 'succeeded' AND lower(result->>'repo') = lower(%s) ORDER BY created_at DESC, id DESC LIMIT 1",
        (session_id, repo),
    )
    row = await cur.fetchone()
    return None if row is None else str(row[0])


def listed(plain: Path, fmt: str = gitobj.SHA1) -> tuple[dict[str, str], frozenset[str]]:
    """`path -> blob` of the files of a plain tar (the workspace digest, `merge_prep`; blob SHAs of the repository's
    object format `fmt`) and the paths of its executable files (owner execute bit, HOT-62)."""
    files: dict[str, str] = {}
    executable: set[str] = set()
    with sealfile.open_read(plain) as source:
        for entry in tarsafe.entries(source, limits=CONTENT_LIMITS, links="refuse", compressed=False):
            if entry.reader is None:
                continue
            files[entry.path] = gitobj.blob_sha_stream(cast(BinaryIO, entry.reader), entry.size, fmt=fmt)
            if entry.mode & 0o100:
                executable.add(entry.path)
    return files, frozenset(executable)


def _open_read(path: Path) -> BinaryIO:
    return sealfile.open_read(path)


async def chunks(path: Path) -> AsyncGenerator[bytes]:
    """The file's bytes in pieces of at most `CHUNK`; opened, read and closed in a worker thread (HOT-52)."""
    source = await bulkio.run(_open_read, path)
    try:
        while chunk := await asyncio.to_thread(source.read, CHUNK):
            yield chunk
    finally:
        await bulkio.run(source.close)


class ChangesRefused(Exception):
    """The guest did not take an import of changes (an older guest, a workspace not as expected, no directory): the
    caller imports the whole tree instead."""


CHANGES_REFUSALS = frozenset({"request_invalid", "state_conflict", "not_found"})


async def import_tar(ctx: OperationContext, target: str, packed: Path, *, changes: bool = False) -> dict[str, Any]:
    """Import a plain tar into the workspace directory `target` with `replace=true`; the guest's counts. `changes`: the
    tar holds only changes (`ChangesRefused` when the guest does not take them)."""
    try:
        guest = await snapshot.guest_for(ctx.env, ctx.session)
    except snapshot.NoGuest:
        raise OperationFailed("not_found", message="The session has no VM on this device.") from None
    length = await bulkio.run(sealfile.plain_size, packed)  # the content of a sealed scratch file
    try:
        async with guest, contextlib.aclosing(chunks(packed)) as stream:
            if changes:
                answer = await guest.import_files(
                    ctx.session.id, target, stream, replace=True, size=length, changes=True
                )
            else:
                answer = await guest.import_files(ctx.session.id, target, stream, replace=True, size=length)
    except GuestRefused as error:
        if changes and error.error in CHANGES_REFUSALS:
            raise ChangesRefused from None
        code, retryable = snapshot.guest_code(error)
        raise OperationFailed(code, retryable=retryable, message="The workspace import failed.") from None
    except GuestError as error:
        code, retryable = snapshot.guest_code(error)
        raise OperationFailed(code, retryable=retryable, message="The workspace import failed.") from None
    files, size = answer.get("files"), answer.get("bytes")
    if type(files) is not int or type(size) is not int or files < 0 or size < 0:
        raise OperationFailed("upstream_error", message="The workspace import answered unexpectedly.")
    return {"files": files, "bytes": size}


async def checkout(ctx: OperationContext, github: GitHubClient) -> dict[str, Any]:
    repo = str(ctx.params["repo"])
    sha = ops.text(ctx.data.get("commit_sha"), ops.SHA_RE)
    await bulkio.run(snapshot.sweep, ctx.context)
    scratch = await bulkio.run(snapshot.fresh, ctx.context, ctx.operation.id, ctx.session.task_id)
    mirror = gitmirror.reads(ctx, github)
    try:
        imported, (files, executable), found = await _fetch_and_import(ctx, github, sha, scratch, mirror)
    except snapshot.TooLarge:
        raise OperationFailed("size_exceeded", message=TOO_LARGE) from None
    except tarsafe.UnsafeArchive as error:
        code = "upstream_error" if error.code == "archive_invalid" else error.code
        raise OperationFailed(code, message="The repository archive was refused.") from None
    finally:
        await bulkio.run(snapshot.remove, ctx.context, ctx.operation.id)
    target = directory(repo)
    ref = ctx.params.get("ref")
    branch = ref if isinstance(ref, str) and not ops.SHA_RE.fullmatch(ref) else None
    # with the execute bits where the guest keeps them (HOT-62): the directory then holds git's modes
    modes = ctx.data.get("modes") is True
    # a digest over every path of the repository: never on the event loop
    known = await bulkio.run(merge_prep.known_of, files, executable=executable if modes else frozenset())
    async with store_session(ctx.context.pool) as conn:
        await merge_prep.end(conn, ctx.session.id, repo)
        await merge_prep.remember(conn, ctx.session.id, target, known)
        # what git holds of the directory now: the reference a checkpoint names (ADR-072 addendum 2026-12-12), with its
        # execute bits where the directory holds them (ADR-4681 section 8)
        base = gittree.Base(target, repo, sha, branch, files, executable=executable if modes else None)
        await gittree.record_checkout(conn, ctx.session.id, base)
    ctx.env.log(
        f"runner.github checkout operation_id={ctx.operation.id} files={found.stats.files}"
        f" skipped={found.stats.skipped}"
    )
    return {"repo": repo, "commit_sha": sha, "dir": target, **imported, **mirror.result()}


async def _fetch_and_import(
    ctx: OperationContext, github: GitHubClient, sha: str, scratch: Path, mirror: gitmirror.Reads
) -> tuple[dict[str, Any], tuple[dict[str, str], frozenset[str]], archives.Archive]:
    """The plain tar of `sha` (`archives.plain`) imported (module docstring); the guest's counts, the files and their
    executable paths, the stats."""
    repo = str(ctx.params["repo"])
    found = await archives.plain(github, repo, sha, snapshot.repository(scratch) / "import.tar", mirror=mirror)
    imported = await import_tar(ctx, directory(repo), found.path)
    # a whole-repository walk: in the growing pool (review of HOT-43); blobs in the format of the commit's ID
    files = await bulkio.run(listed, found.path, gitobj.object_format(sha))
    return imported, files, found


execute = ops.executor(checkout)
