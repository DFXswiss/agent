"""Reading an organization skill set from GitHub, pinned to a commit and kept per commit (ADR-433 section 3).

`load(context, owner_id, source, scope=(org_id, wg_id))` gives the `SkillSet` of a source for one start of a session
in that workgroup:

1. a client with the task owner's own GitHub connection (`owner_client`: the owner's `github` credential record from
   the device's cache, fetched once when it is not cached, opened by the one place of personal connections,
   `credentials.acting.opened_for_start`, only while the owner writes in the session's workgroup and released the
   connection to it, KONZEPT E-72 point 1B; `github.ops.client_of`) - no connection, a record that does not open or is
   not released there, an owner who left the workgroup, a foreign copy of the operator's token or GitHub refusing the
   token (`401`) is `github_not_connected`;
2. the pin: `GET /repos/{repo}/commits/{ref}` - a branch is resolved to the SHA of its head, a SHA stays (and GitHub
   confirms that this connection reads the commit). The client's response cache (HOT-52) answers a SHA without a
   request and asks a branch again with `If-None-Match`;
3. the set kept for `(repository, SHA, manifest)` in `<runner home>/skill-sets/` (`root`), when there is one: a commit
   never changes, and the pin of step 2 already showed that the owner's connection reads it;
4. else the commit's tree (`GET /repos/{repo}/git/trees/{sha}?recursive=1`; `truncated: true` is `tree_truncated`), the
   manifest's blob, the plan of `manifest.plan` (every limit before a blob is read), every planned blob
   (one fetch over the Git protocol, which GitHub does not count, `objects.fetch`, ADR-370 addendum of 2026-12-26; one
   it does not bring with `GET /repos/{repo}/git/blobs/{sha}`, `BLOB_PARALLEL` at once; its decoded size must be the
   tree's) and `manifest.check_skill`; the set is then kept (written to a temporary file and renamed, the least recently
   used kept sets beyond `CACHE_BYTES` removed; keeping is a cache, so a write or trim that fails is a log line through
   `note`, never a failed start);
5. a read or kept set passes the guest's own check before it is used (`manifest.fits_guest`).

GitHub's failures: `404`, `409`, `410`, `422` and `403` (the connection does not reach the repository, the ref or the
manifest does not exist) are `source_not_found`; network errors, `5xx`, rate limits and answers outside their shape
are `source_unreachable`. Each request is bounded by `REQUEST_TIMEOUT_S`, so a stalled GitHub ends an attempt soon, and
each attempt by `LOAD_TIMEOUT_S`, sized for the largest set the limits allow (both `source_unreachable`).
`source_unreachable` is the one passing failure - nothing in the source is wrong - so the load tries again after each
of `RETRY_DELAYS_S` (review 1 of #433: a short GitHub outage must not block every start for an admin); every other
code, and an outage that outlasts the attempts, fails at once. The whole load, attempts and waits, ends within
`TOTAL_TIMEOUT_S`, below the hub watchdog's bound of the start (a retry that would not fit is not made). A failure
names the commit it was pinned to, when the pin succeeded (`Failed.sha`). File work runs outside the event loop's
thread (`bulkio`, HOT-49). Nothing of a set leaves the device but the session's copy: the hub sees no content.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import hashlib
import os
import tempfile
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

from agent_runner import bulkio
from agent_runner.credentials import acting
from agent_runner.credentials.cache import CredentialUnavailable
from agent_runner.github import objects, ops
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.skills import manifest
from agent_runner.skills.manifest import SkillError, SkillSet, Source
from agent_runner.sync.http import HubRefusal, HubTransportError

DIRECTORY = "skill-sets"
CACHE_BYTES = 256 * 1024 * 1024
BLOB_PARALLEL = 8
"""Blob reads of one load at once (like `github.merge_base.BLOB_PARALLEL`)."""
REQUEST_TIMEOUT_S = 30.0
"""One GitHub request of a load, whole: the client's own `github.client.TIMEOUT_S` bounds one HTTP exchange, while the
client may wait for its rate gate and retry within `request()`; this bounds the call, so a request that stalls in
either way ends the attempt (`source_unreachable`)."""
LOAD_TIMEOUT_S = 300.0
"""One attempt: the largest set (`MAX_SKILLS` x `MAX_FILES_PER_SKILL` blobs, `BLOB_PARALLEL` at once) at up to about
0.5 s per request."""
TOTAL_TIMEOUT_S = 480.0
"""Every attempt and wait of one load: with the start's catch-up (`session_request.CATCH_UP_S`) well below the hub
watchdog's 600 s for `vm_ready` (`agent_hub.failover.watchdog.MAX_SECONDS`), so a load that fails ends the start
`skills_unavailable`, never `stalled`."""
MIN_ATTEMPT_S = 30.0
"""No further attempt starts with less time left than this."""
Note = Callable[[str], None]
RETRY_DELAYS_S = (5.0, 20.0)
"""The waits before the second and third attempt after `source_unreachable` (module docstring)."""
NOT_FOUND_KINDS = frozenset({"not_found", "conflict", "gone", "unprocessable", "forbidden"})


class Failed(Exception):
    """A load that failed with its `skill_error` code and the commit it was pinned to (None before the pin)."""

    def __init__(self, code: str, sha: str | None) -> None:
        super().__init__(code)
        self.code = code
        self.sha = sha


def root(context: Any) -> Path:
    """`<runner home>/skill-sets`, next to `tmp` and not emptied at a daemon start (a commit never changes)."""
    return Path(context.config.tmp_dir).parent / DIRECTORY


def kept_name(source: Source, sha: str) -> str:
    """The file of a kept set: a hash of the repository (case-insensitive like GitHub), commit and manifest."""
    seed = "\n".join((source.repo.lower(), sha, source.manifest))
    return hashlib.sha256(seed.encode("utf-8")).hexdigest() + ".json"


def failure(error: GitHubError) -> SkillError:
    """The skill error of a GitHub failure (module docstring)."""
    if error.kind == "unauthorized":
        return SkillError("github_not_connected")
    if error.kind in NOT_FOUND_KINDS:
        return SkillError("source_not_found")
    return SkillError("source_unreachable")


@asynccontextmanager
async def owner_client(context: Any, owner_id: str, org_id: str, wg_id: str) -> AsyncIterator[GitHubClient]:
    """A client with the owner's own GitHub connection released to the session's workgroup (module docstring)."""
    try:
        async with (
            acting.opened_for_start(context, owner_id, org_id, wg_id) as body,
            ops.client_of(context, body, owner_id) as client,
        ):
            yield client
    except (CredentialUnavailable, HubRefusal, ops.NotConnected):
        raise SkillError("github_not_connected") from None
    except HubTransportError:
        raise SkillError("source_unreachable") from None


async def _get(github: GitHubClient, path: str, params: dict[str, str | int] | None = None) -> dict[str, Any]:
    try:
        answer = await asyncio.wait_for(github.request("GET", path, params=params), REQUEST_TIMEOUT_S)
    except GitHubError as error:
        raise failure(error) from None
    except TimeoutError:
        raise SkillError("source_unreachable") from None
    if not isinstance(answer.data, dict):
        raise SkillError("source_unreachable")
    return answer.data


def _repo(source: Source) -> str:
    return "/repos/" + quote(source.repo, safe="/")


async def pin(github: GitHubClient, source: Source) -> str:
    """The commit SHA of the source's ref (module docstring, step 2)."""
    data = await _get(github, f"{_repo(source)}/commits/{quote(source.ref, safe='')}")
    sha = data.get("sha")
    if not isinstance(sha, str) or len(sha) != 40 or any(c not in "0123456789abcdef" for c in sha):
        raise SkillError("source_unreachable")
    return sha


async def blob(github: GitHubClient, source: Source, sha: str, size: int) -> bytes:
    """One blob's bytes; its size must be the one the tree named."""
    data = await _get(github, f"{_repo(source)}/git/blobs/{sha}")
    content = data.get("content")
    if data.get("encoding") != "base64" or not isinstance(content, str):
        raise SkillError("source_unreachable")
    try:
        found = base64.b64decode(content.replace("\n", ""), validate=True)
    except (binascii.Error, ValueError):
        raise SkillError("source_unreachable") from None
    if len(found) != size:
        raise SkillError("source_unreachable")
    return found


async def _bring(github: GitHubClient, source: Source, shas: Sequence[str]) -> None:
    """Fetch the blobs `shas` with one Git fetch, so `blob` finds them kept (module docstring, step 4)."""
    with contextlib.suppress(TimeoutError):
        async with asyncio.timeout(REQUEST_TIMEOUT_S):
            await objects.fetch(github, source.repo, shas)


def read(path: Path) -> SkillSet | None:
    """A kept set (its access time renewed for the trim); None when there is none or it is damaged."""
    try:
        text = path.read_text(encoding="utf-8")
        os.utime(path)
    except (OSError, UnicodeDecodeError):
        return None
    return SkillSet.from_json(text)


async def _take(github: GitHubClient, source: Source, sha: str) -> SkillSet:
    """Steps 4 of the module docstring."""
    data = await _get(github, f"{_repo(source)}/git/trees/{sha}", {"recursive": 1})
    tree = data.get("tree")
    if data.get("truncated") is True:
        raise SkillError("tree_truncated")
    if not isinstance(tree, list) or not all(isinstance(entry, dict) for entry in tree):
        raise SkillError("source_unreachable")
    entry = next((e for e in tree if e.get("path") == source.manifest), None)
    if entry is None or entry.get("type") != "blob":
        raise SkillError("source_not_found")
    if str(entry.get("mode")) == manifest.LINK_MODE:
        raise SkillError("symlink")
    size = entry.get("size")
    if type(size) is not int or not isinstance(entry.get("sha"), str):
        raise SkillError("source_unreachable")
    if size > manifest.MAX_MANIFEST_BYTES:
        raise SkillError("size_exceeded")
    await _bring(github, source, [str(entry["sha"])])
    dirs = manifest.listed(await blob(github, source, str(entry["sha"]), size))
    plans = manifest.plan(tree, source.manifest, dirs)
    wanted = [(blob_sha, length) for planned in plans for _path, blob_sha, length in planned.files]
    await _bring(github, source, [blob_sha for blob_sha, _length in wanted])
    found = await _blobs(github, source, wanted)
    skills, start = [], 0
    for planned in plans:
        paths = [path for path, _blob_sha, _length in planned.files]
        skills.append(manifest.check_skill(planned, dict(zip(paths, found[start : start + len(paths)], strict=True))))
        start += len(paths)
    return SkillSet(source, sha, tuple(skills))


async def _blobs(github: GitHubClient, source: Source, wanted: list[tuple[str, int]]) -> list[bytes]:
    """The blobs in the order asked, at most `BLOB_PARALLEL` at once; the first failure cancels the others."""
    limit = asyncio.Semaphore(BLOB_PARALLEL)

    async def one(blob_sha: str, length: int) -> bytes:
        async with limit:
            return await blob(github, source, blob_sha, length)

    tasks = [asyncio.ensure_future(one(blob_sha, length)) for blob_sha, length in wanted]
    try:
        return list(await asyncio.gather(*tasks))
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def trim(directory: Path, keep_bytes: int) -> int:
    """Remove the least recently used kept sets until the rest fits `keep_bytes`; the number removed."""
    files = sorted(directory.glob("*.json"), key=lambda path: path.stat().st_atime, reverse=True)
    used, removed = 0, 0
    for path in files:
        used += path.stat().st_size
        if used > keep_bytes:
            path.unlink(missing_ok=True)
            removed += 1
    return removed


def _keep(directory: Path, name: str, found: SkillSet) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=directory, prefix=".kept-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(found.to_json())
        os.replace(temporary, directory / name)
    except BaseException:
        # a failed write (a full disk) leaves no partial file, which `trim` would never count or remove
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise
    trim(directory, CACHE_BYTES)


async def _load(
    context: Any, owner_id: str, source: Source, pinned: list[str], note: Note, *, scope: tuple[str, str]
) -> SkillSet:
    async with owner_client(context, owner_id, *scope) as github:
        sha = await pin(github, source)
        pinned.append(sha)
        directory, name = root(context), kept_name(source, sha)
        kept = await bulkio.run(read, directory / name)
        if kept is not None and kept.sha == sha and kept.source == source:
            return manifest.fits_guest(kept)
        found = manifest.fits_guest(await _take(github, source, sha))
    try:
        await bulkio.run(_keep, directory, name, found)
    except OSError as error:
        # keeping is a cache: a full disk or a kept set another start just removed costs a read next time, not a start
        note(f"skills keep_failed sha={sha} error={type(error).__name__}")
    return found


def _quiet(_text: str) -> None:
    return None


async def _attempt(
    context: Any, owner_id: str, source: Source, timeout: float, note: Note = _quiet, *, scope: tuple[str, str]
) -> SkillSet:
    pinned: list[str] = []
    try:
        return await asyncio.wait_for(_load(context, owner_id, source, pinned, note, scope=scope), timeout)
    except SkillError as error:
        raise Failed(error.code, pinned[0] if pinned else None) from None
    except TimeoutError:
        raise Failed("source_unreachable", pinned[0] if pinned else None) from None


async def load(
    context: Any,
    owner_id: str,
    source: Source,
    timeout: float = LOAD_TIMEOUT_S,
    *,
    scope: tuple[str, str],
    delays: Sequence[float] = RETRY_DELAYS_S,
    total: float = TOTAL_TIMEOUT_S,
    note: Note = _quiet,
    clock: Callable[[], float] | None = None,
) -> SkillSet:
    """The set of `source` for a start (module docstring); `Failed` with the code and the pinned commit. `note` takes
    the log line of a set that could not be kept. Every attempt and wait ends within `total`: an attempt gets at most
    the time left, and none starts with less than `MIN_ATTEMPT_S` left."""
    now = clock if clock is not None else asyncio.get_running_loop().time
    deadline = now() + total
    waits = iter(delays)
    while True:
        try:
            return await _attempt(context, owner_id, source, min(timeout, deadline - now()), note, scope=scope)
        except Failed as failure:
            delay = next(waits, None)
            if failure.code != "source_unreachable" or delay is None or deadline - now() - delay < MIN_ATTEMPT_S:
                raise
            await asyncio.sleep(delay)
