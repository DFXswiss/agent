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

The session VM fetches the archive itself (ADR-2020 ML-06, the hand-over of ML-20's `ci.github.archive_url`,
16-ci-runners.md) when the client reads GitHub (`GUEST_WEB`) and the guest of the session's VM has
`guest_features.FILES_FETCH` (`guest_fetches`): the runner asks GitHub for `/repos/{r}/tarball/{sha}` without
following the redirect (`GitHubClient.location`) and hands the guest only that short-lived link of GitHub's codeload
host (`files/fetch`, `agent_guest.fetch`); the token stays on the runner. The guest checks the link, downloads it
without proxy and redirects, repacks it with the rules of `tarsafe.repack`, imports it as above and answers the file
listing (path, git blob in the commit's object format, mode), which is parsed and held to its contract in the pool
(`answer_of`) and recorded as below, so the repository's bytes never pass the runner's event loop. A link the guest
would refuse (`guest_link`), or a guest that could not download the archive or whose answer would exceed the
runner's bound (`FALLBACK_CAUSES`; the guest refuses before anything moves), leaves the checkout to the runner's way,
logged as
`runner.github checkout_fetch ... state=runner cause=<cause>`; the guest's refusals of the archive keep the runner's
codes (`fetch_refusal`). That way costs one request per checkout and keeps no archive on the runner's disk.

Result `{repo, commit_sha, dir, files, bytes}` (the guest's counts). The base SHA per (session, repository) that
`github.commit` needs when its branch does not exist yet is this stored result (`base_sha`), so it survives restarts
without a table of its own; so is whether the directory holds git's modes (`modes_kept`, HOT-62): the `modes` of the
latest succeeded `github.checkout` or `github.merge_base` (with an import) of the repository in the session.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO, TypeGuard, cast
from urllib.parse import urlsplit

from agent_runner import bulkio, sealfile
from agent_runner.contexts import gittree
from agent_runner.github import access, archives, gitobj, merge_prep, objects, ops, snapshot, tarsafe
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
REFUSED = "The repository archive was refused."
CHUNK = 1024 * 1024
GUEST_WEB = "https://github.com"
"""The web host whose tarballs a guest downloads itself: GitHub's, whose tarball links name `CODELOAD` (a GitHub double
or another web host keeps the runner's way)."""
CODELOAD = "codeload.github.com"
LINK_MAX = 4096
FALLBACK_CAUSES = frozenset({"fetch_failed", "fetch_refused", "answer_too_large"})
"""The causes of a guest's `unavailable` answer to `files/fetch` after which the runner's way takes the checkout: the
guest could not download the archive (no connection, TLS, a read, an incomplete answer, a full disk, its deadline, or
an answer other than `200`), or its listing would exceed `guestlink.client.FETCH_ANSWER_MAX_BYTES`; in each case the
guest moved nothing into place."""
EXEC_MODE = "100755"
GIT_MODES = frozenset({"100644", EXEC_MODE})
ANSWER_KEYS = frozenset({"files", "bytes", "skipped", "listing"})
ITEM_KEYS = frozenset({"path", "blob", "mode"})
COUNT_MAX = 2**53 - 1
"""The largest count of the answer (`common.json#/$defs/count`)."""
PATH_MAX = 4096
"""The longest path of the listing (`objects.json#/$defs/rel_path`)."""
FORBIDDEN_SEGMENTS = frozenset({"", ".", ".."})
CONTROL_RE = re.compile(r"[\x00-\x1f]")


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


@dataclass(frozen=True)
class Fetched:
    """A checkout in the workspace: the guest's counts, `path -> blob` of its files, their executable paths and the
    facts of the log line."""

    imported: dict[str, Any]
    files: dict[str, str]
    executable: frozenset[str]
    facts: str


async def checkout(ctx: OperationContext, github: GitHubClient) -> dict[str, Any]:
    repo = str(ctx.params["repo"])
    sha = ops.text(ctx.data.get("commit_sha"), ops.SHA_RE)
    fetched = await _through_guest(ctx, github, repo, sha) if await guest_fetches(ctx, github) else None
    if fetched is None:
        fetched = await _through_runner(ctx, github, repo, sha)
    target = directory(repo)
    ref = ctx.params.get("ref")
    branch = ref if isinstance(ref, str) and not ops.SHA_RE.fullmatch(ref) else None
    files = fetched.files
    async with store_session(ctx.context.pool) as conn:
        await merge_prep.end(conn, ctx.session.id, repo)
        # with the execute bits where the guest keeps them (HOT-62): the directory then holds git's modes
        kept = fetched.executable if ctx.data.get("modes") is True else frozenset()
        await merge_prep.remember(conn, ctx.session.id, target, merge_prep.known_of(files, executable=kept))
        # what git holds of the directory now: the reference a checkpoint names (ADR-072 addendum 2026-12-12)
        await gittree.record_checkout(conn, ctx.session.id, gittree.Base(target, repo, sha, branch, files))
    ctx.env.log(f"runner.github checkout operation_id={ctx.operation.id} {fetched.facts}")
    return {"repo": repo, "commit_sha": sha, "dir": target, **fetched.imported}


async def _through_runner(ctx: OperationContext, github: GitHubClient, repo: str, sha: str) -> Fetched:
    """The archive downloaded, repacked and streamed into the guest by the runner (module docstring)."""
    await bulkio.run(snapshot.sweep, ctx.context)
    scratch = await bulkio.run(snapshot.fresh, ctx.context, ctx.operation.id, ctx.session.task_id)
    try:
        imported, (files, executable), found = await _fetch_and_import(ctx, github, repo, sha, scratch)
    except snapshot.TooLarge:
        raise OperationFailed("size_exceeded", message=TOO_LARGE) from None
    except tarsafe.UnsafeArchive as error:
        code = "upstream_error" if error.code == "archive_invalid" else error.code
        raise OperationFailed(code, message=REFUSED) from None
    finally:
        await bulkio.run(snapshot.remove, ctx.context, ctx.operation.id)
    facts = f"files={found.stats.files} skipped={found.stats.skipped}"
    return Fetched(imported, files, executable, facts)


# -- the session VM fetches the archive itself (ML-06) -----------------------------------------------------------------


def guest_link(url: str) -> bool:
    """A tarball link the guest downloads (module docstring): `https://codeload.github.com/...`, no user info, no port,
    printable ASCII without a backslash, at most `LINK_MAX` characters - what the guest checks once more
    (`agent_guest.fetch.link_ok`)."""
    if len(url) > LINK_MAX or not all("!" <= char <= "~" and char != "\\" for char in url):
        return False
    try:
        parts = urlsplit(url)
        port = parts.port
    except ValueError:
        return False
    named = parts.username is not None or parts.password is not None or port is not None
    return parts.scheme == "https" and parts.netloc == CODELOAD and not named


async def guest_fetches(ctx: OperationContext, github: GitHubClient) -> bool:
    """Whether the session's guest downloads the archive itself: the client reads GitHub (`GUEST_WEB`, whose tarball
    links name `CODELOAD`) and the guest of the session's VM has `guest_features.FILES_FETCH`; a session without a VM
    takes the runner's way, which refuses it as before."""
    if github.web_url.rstrip("/") != GUEST_WEB or ctx.session.vm_id is None:
        return False
    async with store_session(ctx.context.pool) as conn:
        return await guest_features.current_guest(conn, ctx.session.vm_id, guest_features.FILES_FETCH)


async def _through_guest(ctx: OperationContext, github: GitHubClient, repo: str, sha: str) -> Fetched | None:
    """The guest downloads the archive behind the tarball's short-lived codeload link and imports it (module
    docstring); None when the runner's way takes over: a link the guest would refuse, or a download the guest could
    not make (`FALLBACK_CAUSES`), each logged with its cause."""
    url = await github.location(f"/repos/{repo}/tarball/{sha}")
    if not guest_link(url):
        ctx.env.log(f"runner.github checkout_fetch operation_id={ctx.operation.id} state=runner cause=link_refused")
        return None
    fmt = gitobj.object_format(sha)
    try:
        guest = await snapshot.guest_for(ctx.env, ctx.session)
    except snapshot.NoGuest:
        raise OperationFailed("not_found", message="The session has no VM on this device.") from None
    try:
        async with guest:
            raw = await guest.fetch_files(ctx.session.id, directory(repo), url, fmt)
    except GuestRefused as error:
        if error.error == "unavailable" and error.cause in FALLBACK_CAUSES:
            ctx.env.log(
                f"runner.github checkout_fetch operation_id={ctx.operation.id} state=runner cause={error.cause}"
            )
            return None
        raise fetch_refusal(error) from None
    except GuestError as error:
        code, retryable = snapshot.guest_code(error)
        raise OperationFailed(code, retryable=retryable, message="The workspace import failed.") from None
    try:
        imported, files, executable, skipped = await bulkio.run(answer_of, raw, fmt)
    except ValueError:
        raise OperationFailed("upstream_error", message="The workspace import answered unexpectedly.") from None
    return Fetched(imported, files, executable, f"files={len(files)} skipped={skipped} fetched=guest")


def fetch_refusal(error: GuestRefused) -> OperationFailed:
    """The operation's failure for a refused `files/fetch`: the codes of the runner's own refusals of an archive
    (`size_exceeded`, `path_invalid`, an archive that is none `upstream_error`), else those of a refused import."""
    if error.error == "size_exceeded":
        return OperationFailed("size_exceeded", message=TOO_LARGE)
    if error.error == "path_invalid":
        return OperationFailed("path_invalid", message=REFUSED)
    if error.error == "request_invalid" and error.cause == "archive_invalid":
        return OperationFailed("upstream_error", message=REFUSED)
    code, retryable = snapshot.guest_code(error)
    return OperationFailed(code, retryable=retryable, message="The workspace import failed.")


def answer_of(raw: bytes, fmt: str) -> tuple[dict[str, Any], dict[str, str], frozenset[str], int]:
    """The guest's counts, `path -> blob` and the executable paths of a `files/fetch` answer and the number of members
    it left out; `ValueError` for an answer outside its contract (`guest/session-files-fetch.response.json`): a field
    missing or unknown, a count that is no integer of 0 to `COUNT_MAX`, more than `CONTENT_LIMITS.max_entries` entries,
    an entry with a field missing or unknown, a path that is no relative path of the listing (`listing_path`) or comes
    twice, a mode other than git's two of a file, a blob not in the commit's format, or a file count other than the
    listing's. Runs in the pool, before anything of it is recorded: the listing names every file of the repository."""
    try:
        data = json.loads(raw)
    except RecursionError:
        raise ValueError("nesting") from None
    if not isinstance(data, dict) or set(data) != ANSWER_KEYS:
        raise ValueError("answer")
    count, size, skipped = (_count(data[key]) for key in ("files", "bytes", "skipped"))
    listing = data["listing"]
    if not isinstance(listing, list) or len(listing) > CONTENT_LIMITS.max_entries:
        raise ValueError("listing")
    files: dict[str, str] = {}
    executable: set[str] = set()
    for item in listing:
        path, blob, executes = _entry(item, fmt)
        if path in files:
            raise ValueError("listing")
        files[path] = blob
        if executes:
            executable.add(path)
    if len(files) != count:
        raise ValueError("files")
    return {"files": count, "bytes": size}, files, frozenset(executable), skipped


def _count(value: object) -> int:
    """A count of the answer (`common.json#/$defs/count`); `ValueError` otherwise."""
    if type(value) is not int or not 0 <= value <= COUNT_MAX:
        raise ValueError("counts")
    return value


def _entry(item: object, fmt: str) -> tuple[str, str, bool]:
    """Path, blob and whether git's mode executes, of one entry of the listing; `ValueError` outside the contract."""
    if not isinstance(item, dict) or set(item) != ITEM_KEYS:
        raise ValueError("listing")
    path, blob, mode = item["path"], item["blob"], item["mode"]
    if not isinstance(mode, str) or mode not in GIT_MODES:
        raise ValueError("mode")
    if not listing_path(path):
        raise ValueError("path")
    if not isinstance(blob, str) or len(blob) != gitobj.OID_LENGTHS[fmt] or not gitobj.OID_RE.fullmatch(blob):
        raise ValueError("blob")
    return path, blob, mode == EXEC_MODE


def listing_path(path: object) -> TypeGuard[str]:
    """A path of the listing: relative as `objects.json#/$defs/rel_path` (1 to `PATH_MAX` characters, no leading `/`,
    no control character), with the segment rules the guest applies (no empty, `.`, `..` or `.git` segment)."""
    if not isinstance(path, str) or not 0 < len(path) <= PATH_MAX or path.startswith("/") or CONTROL_RE.search(path):
        return False
    return not any(segment in FORBIDDEN_SEGMENTS or segment.casefold() == ".git" for segment in path.split("/"))


async def _fetch_and_import(
    ctx: OperationContext, github: GitHubClient, repo: str, sha: str, scratch: Path
) -> tuple[dict[str, Any], tuple[dict[str, str], frozenset[str]], archives.Archive]:
    """The plain tar of `sha` (`archives.plain`) imported (module docstring); the guest's counts, the files and their
    executable paths, the stats."""
    found = await archives.plain(github, repo, sha, snapshot.repository(scratch) / "import.tar")
    imported = await import_tar(ctx, directory(repo), found.path)
    # a whole-repository walk: in the growing pool (review of HOT-43); blobs in the format of the commit's ID
    files = await bulkio.run(listed, found.path, gitobj.object_format(sha))
    return imported, files, found


execute = ops.executor(checkout)
