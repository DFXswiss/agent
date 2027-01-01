"""`github.merge_base` (ADR-084 section 4, 03-api.md section 9, 05-runner.md section 12.1): the base of a pull request
merged into its head in the session workspace, with conflict markers where both sides changed the same lines. No
commit, no ref update; the merge commit is `github.commit` with `merge: true`.

Pre-check (after the identity resolution of ADR-078; no dedupe slot - every call prepares anew):

1. `GET /repos/{r}` (access: `access.repository`); `GET /repos/{r}/pulls/{n}` (`404` -> `not_found`): open and not
   merged (else `merge_unsupported`); then where a write goes (`fork.route`, as `access.writable`). The head in the
   same repository needs an identity that writes the repository itself, not only through its fork (`writes_here`):
   without a choice the resolution takes such a one and the pre-check runs again with it, else `repo_read_only` with
   the next step (`identity.WriterNeeded`, #2596); the merge commit and its push act with the identity of the
   preparation. Or the head in the fork the writes of the acting identity go to (`fork.route`, HOT-33) with a head
   this task created (`results.own_commits`, the bound of
   `github.rebase`): the merge commit of `github.commit` and the push then go to that fork branch, which the pull
   request is updated on; a head in any other repository (another account's fork, a deleted one) or a fork head the
   task did not write is `merge_unsupported` (`OTHER_FORK`, `NOT_OWN`); the head branch must not be protected by the
   workgroup settings (`branch_protected`). The repository holds the head commit of every pull request
   (`refs/pull/<n>/head`), so every read below stays in it; only the writes of a fork's merge go to the fork;
2. the **base tip** `GET /repos/{r}/git/ref/heads/{base}` (GitHub's `base.sha` of the pull request can lag behind;
   missing -> `not_found`) and the merge base `GET /repos/{r}/compare/{tip}...{head}` (`merge_base_commit`; no
   common history -> `merge_unsupported`); `up_to_date` iff the merge base is the tip - nothing else happens then;
3. **workspace protection** (unless `discard`): one export of `repos/<owner>/<name>` (a missing or empty directory is
   clean); anything the export skipped (a link, a special file, a protected name the session wrote) is
   `workspace_dirty`; the regular files must equal the head's tree (regular files without protected names) or the digest
   the runner stored for the directory (`merge_prep.remembered`: the last checkout or preparation, or the snapshot of a
   succeeded commit - then only while the head or the branch it was committed to (in the fork for a fork's head)
   contains that commit, else
   `workspace_dirty`, push first); anything else is `workspace_dirty` naming up to 20 paths. Where the directory holds
   git's modes (`checkout.modes_kept`, HOT-62), a `chmod` not committed yet is a change as well: against the head a
   file whose mode differs from the head's, against the remembered state its digest, which then names the execute bits
   (`merge_prep.digest`). The message tells the session to commit and push, and to discard only after it
   compared the whole directory with the branch and pushed to a branch of its own whatever it did not write or still
   needs (ADR-084 as amended by #3282: no session waits for an approval). The data notes
   whether the guest keeps file modes (`modes`, as for `github.checkout`).

A failure of one of the four requests of steps 1 and 2 (the repository, the pull request, the base tip, the compare),
including the checks of the shape of its answer, names that request and GitHub's answer instead of the general
sentence of `access.client` (`request_failed`, as HOT-56 rule 3 does for the search of a fork): `upstream_error` with
the method and path and `HTTP <status> (<kind>)`, for `unreachable` the transport error's class and the client's time
limit, for an answer without a status "not a valid answer"; and one log line `runner.github merge_base_request_failed`
with the operation, the request, the kind, the status and the cause (never a token or a body). The refusals of those
requests keep their handling: a `404` the step names above, a `403` `access.client` names with the next step
(`reach.forbidden`), `401`, an organisation's SSO requirement and `rate_limited` (held for GitHub's quota, HOT-52). A
`5xx` or `unreachable` is named and logged as well and stays held by the pipeline for GitHub that did not answer
(HOT-52), which answers with its own sentences (`pipeline.UNAVAILABLE_MESSAGE`, `UNAVAILABLE_TIMEOUT`): there the log
line names the request.

Executor (HOT-43; no slot, nothing waits for a place: everything before the import within `LIMIT_S` seconds, else
`timeout` with the workspace unchanged - a started import is never cut off; one log line per phase, `Progress`): the
trees of the merge base, the head and the base tip (`GET /git/trees/{sha}?recursive=1` of each commit,
`commit_listing`; a truncated listing is `size_exceeded`), merged by `merge3.merge_entries`. The contents
the result needs - every regular file of the result outside protected names, and the three versions of every file
changed on both sides - come first from the pre-check's export of the workspace (kept in the operation's scratch
directory, already checked against the manifest), then from one Git fetch of the missing blobs, which GitHub does not
count (`objects.fetch`, rows R-103 and R-104 of the request inventory), and, when that brings too few, while more than
`BLOB_READS_CHEAP` are missing, from the base's tarball and the head's (`archives.plain`, one request each; each
archive at most 512 MiB, read as untrusted through `tarsafe`), **each member checked against its blob SHA**; the rest
is read with `GET /git/blobs/{sha}`, up to `BLOB_PARALLEL` at once, and checked as well (at most `MAX_BLOB_READS`,
else `size_exceeded`). Contents are stored once per blob SHA in the scratch
directory; a content GitHub sent once is never asked again (`quota.ResponseCache`). Files changed
on both sides: `merge_lists.merge_text` for text (clean, or a generated list whose rows decide the conflict of its
lines, ADR-3037 -> the merged version; conflict -> the version with markers,
`content`, or for a protected name the head's version, `protected`), the head's version for anything else (`binary`,
`protected` for a protected name). The merged regular files without protected names are written as one plain tar
(files `0600`, `0700` for a merged mode `100755` - HOT-62 -, directories `0700`) and imported into
`repos/<owner>/<name>` with `replace=true` (the directory and the import of `github.checkout`).

Then the preparation is stored (`merge_prep.save`): every path whose result differs from the head, every conflict, the
head's and base's entries of the conflicts without markers and the marker-like lines the head's and base's versions of
every `content` conflict already contain; and the digest of the imported files. A protected text merged at blob level is
uploaded where the merge commit is written - the fork for a fork's head - with one push over the Git protocol
(`gitsend.held`; `POST /git/blobs` when GitHub takes none): the merge commit refers to it, the workspace never holds
it. Result `{repo, number, branch, base, head_sha, base_sha, merge_base_sha, up_to_date, conflicts (at most 1 000, by
path), conflicts_total, dir, files, bytes, source?, mirror_fallback?}`: the last two only when the merge read a whole
commit, from the Git mirror or from GitHub (`gitmirror.Reads.result`, ADR-4717).
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import io
import json
import os
import tarfile
import time
from collections.abc import AsyncIterator, Callable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

from agent_runner import bulkio, sealfile
from agent_runner.github import (
    access,
    archives,
    artefacts,
    checkout,
    fork,
    gitdata,
    gitmirror,
    gitobj,
    gitsend,
    identity,
    merge3,
    merge_lists,
    merge_prep,
    objects,
    ops,
    pullbatch,
    reach,
    snapshot,
    tarsafe,
)
from agent_runner.github.client import TIMEOUT_S, GitHubClient, GitHubError
from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.operations import results
from agent_runner.operations.extensions import (
    CheckFailed,
    OperationContext,
    OperationFailed,
    PrecheckRequest,
    PrecheckResult,
)
from agent_runner.operations.rules import branch_valid, protected
from agent_runner.orgs.db import session as store_session
from agent_runner.sync.runtime import SyncRuntime, runtime

MAX_CONFLICTS_LISTED = 1000
MAX_PATHS_NAMED = 20
MAX_BLOB_READS = 1000
BLOB_READS_CHEAP = 20
"""Missing contents read one by one before an archive is cheaper (HOT-52: one request instead of many)."""
BLOB_PARALLEL = 8
LIMIT_S = 600.0
"""The time limit of the executor (HOT-43): a merge that takes longer fails with `timeout` instead of hanging."""
TIMED_OUT = (
    "The merge took longer than 10 minutes and was stopped; the workspace is unchanged. Call github.merge_base again."
)
NOT_OPEN = "The pull request is not open."
OTHER_FORK = (
    "The head branch of pull request #{number} is in {fork}, where the writes of this task's GitHub account do not"
    " go: the platform merges the base only into a branch it writes."
)
NOT_OWN = (
    "The head of pull request #{number} in the fork {fork} was not created by this task: the platform merges the base"
    " only into the task's own branch."
)
DELETED_FORK = "(a deleted fork)"


def fork_refusal(text: str, number: int, fork: str | None) -> str:
    """A message of `merge_unsupported` for a head in a fork (`OTHER_FORK`, `NOT_OWN`), at most 1024 characters."""
    return text.format(number=number, fork=fork or DELETED_FORK)[:1024]


NO_HISTORY = "The head and the base of the pull request have no common history."
MISSING_BASE = "The base branch of the pull request does not exist."
TOO_MANY_BLOBS = "The merge needs more single file reads than allowed."
TREE_TOO_LARGE = "A tree of the merge is too large to list."
LISTING_QUERY = gitdata.LISTING_QUERY
"""The query of GitHub's recursive listing of a commit's tree (`commit_listing`)."""
WHAT_TO_DO = (
    " Commit and push them first, then call github.merge_base again. discard: true replaces the whole directory for"
    " good, also changes not named here: use it only after you compared the whole directory with the branch and pushed"
    " to a branch of its own whatever you did not write or the task still needs."
)
UNPUSHED = "The workspace holds a commit that is not pushed yet: push it first."
Files = dict[str, tuple[str, str]]


def _dirty(paths: list[str]) -> CheckFailed:
    named = ", ".join(paths[:MAX_PATHS_NAMED])
    more = f" and {len(paths) - MAX_PATHS_NAMED} more" if len(paths) > MAX_PATHS_NAMED else ""
    return CheckFailed(
        "workspace_dirty",
        message=f"The workspace directory has changes that are not committed: {named}{more}." + WHAT_TO_DO,
    )


REQUEST_FAILED = "GitHub did not answer the pre-check of github.merge_base as expected: {request} failed: {answer}."
NEXT_STEP = (
    " Next step: request the operation again; if it fails the same way, report this message to the maintainers of the"
    " platform."
)
NOT_VALID = "not a valid answer (a body that is not JSON, larger than the limit, or of an unexpected shape)"
PASS_ON = frozenset({"rate_limited", "unauthorized"})
"""Kinds that keep their own handling (`access.client`; `rate_limited` is held for GitHub's quota, HOT-52)."""


def answer_of(error: GitHubError) -> str:
    """GitHub's answer for a message (module docstring): the HTTP status and kind, the transport error of
    `unreachable` with the client's time limit, or "not a valid answer"."""
    if error.kind == "unreachable":
        return f"no answer ({error.cause or 'no cause named'}; the time limit is {TIMEOUT_S:g} s)"
    if error.status is None:
        return NOT_VALID
    return f"HTTP {error.status} ({error.kind})"


def _printable(text: str) -> str:
    return "".join(char if " " <= char <= "~" else "?" for char in text)


def request_failed(request: str, error: GitHubError) -> str:
    """The message of `upstream_error` for a failed request of the pre-check: printable ASCII, at most 1024
    characters, always ending with the next step (a long request is cut, never the step)."""
    answer = answer_of(error)
    room = 1024 - len(REQUEST_FAILED.format(request="", answer=answer) + NEXT_STEP)
    named = _printable(request)
    if len(named) > room:
        named = named[: room - 3] + "..."
    return _printable(REQUEST_FAILED.format(request=named, answer=answer) + NEXT_STEP)


@asynccontextmanager
async def _named(request: PrecheckRequest, github: GitHubClient, method: str, path: str) -> AsyncIterator[None]:
    """A request of the pre-check (with the checks of its answer) whose failure names the request (module
    docstring); the failures with their own handling pass on to `access.client`."""
    try:
        yield
    except GitHubError as error:
        # a repository GitHub does not show an App's token: its client asks for the installation (`ops.app_client`)
        if error.kind in PASS_ON or error.sso or error.moved is not None or error.missing is not None:
            raise
        if reach.forbidden(github, request.params.get("repo"), error) is not None:
            raise
        write = line_writer(request.context)
        if write is not None:
            write(
                f"runner.github merge_base_request_failed operation_id={request.operation.id} method={method}"
                f" path={_printable(path)} kind={error.kind} status={error.status or '-'} cause={error.cause or '-'}"
            )
        raise CheckFailed("upstream_error", message=request_failed(f"{method} {path}", error)) from None


def _ref_path(repo: str, branch: str) -> str:
    return f"/repos/{repo}/git/ref/heads/{quote(branch, safe='/')}"


async def _pull(github: GitHubClient, repo: str, number: int) -> dict[str, Any]:
    try:
        answer = await github.request("GET", f"/repos/{repo}/pulls/{number}")
    except GitHubError as error:
        if error.kind == "not_found":
            raise CheckFailed("not_found", message="The pull request does not exist.") from None
        raise
    data = ops.obj(answer.data)
    head, base = ops.obj(data.get("head")), ops.obj(data.get("base"))
    if data.get("state") != "open" or data.get("merged") is True:
        raise CheckFailed("merge_unsupported", message=NOT_OPEN)
    head_repo = head.get("repo")
    name = ops.obj(head_repo).get("full_name") if head_repo is not None else None
    if not isinstance(name, str):
        raise CheckFailed("merge_unsupported", message=fork_refusal(OTHER_FORK, number, None))
    refs = (head.get("ref"), base.get("ref"))
    if not all(branch_valid(ref) for ref in refs):
        raise ops.invalid()
    found: dict[str, Any] = {
        "head_ref": str(refs[0]),
        "head_sha": ops.text(head.get("sha"), ops.SHA_RE),
        "base_ref": str(refs[1]),
    }
    if name.lower() != repo.lower():
        found["fork"] = ops.text(name, ops.REPO_RE)
    if (named := ops.repo_id(head_repo)) is not None:
        found["head_repo_id"] = named  # the result's: GitHub's ID of the head's repository
    return found


async def writes_here(github: GitHubClient, repo: str, info: Mapping[str, Any], number: int) -> None:
    """A head in the repository itself (module docstring, step 1): the acting identity writes the repository, not only
    through its fork (`fork.route`), else `identity.WriterNeeded`. The merge commit of `github.commit`, which asks the
    same (`commit._merge_here`), would otherwise be built in that fork, and never reach the pull request."""
    if fork.app_writes_itself(github) or fork.may_push(info):
        return
    login = await fork.login(github)
    values = {"login": login, "rights": fork.rights(info), "number": str(number)}
    raise identity.WriterNeeded(fork.read_only(github, repo, "head_here", **values))


async def _own_fork(request: PrecheckRequest, routed: Mapping[str, Any] | None, pull: Mapping[str, str]) -> None:
    """A head in a fork (module docstring, step 1): the fork the writes of the acting identity go to (`fork.route`)
    and a head this task created (`results.own_commits`, as `github.rebase` bounds it); `merge_unsupported` else."""
    fork, number = pull["fork"], int(request.params["number"])
    target = routed.get("repo") if routed is not None else None
    if not isinstance(target, str) or target.lower() != fork.lower():
        raise CheckFailed("merge_unsupported", message=fork_refusal(OTHER_FORK, number, fork))
    session = request.session
    own = await results.own_commits(
        request.context,
        request.context.pool,
        session.task_id,
        wg_id=session.wg_id,
        storage_key=cast(SyncRuntime, runtime(request.context)).storage_key,
        needed=pull["head_sha"],
    )
    if pull["head_sha"] not in own:
        raise CheckFailed("merge_unsupported", message=fork_refusal(NOT_OWN, number, fork))


async def _tip(github: GitHubClient, repo: str, branch: str) -> str:
    """The tip of `branch` (`not_found` when it is missing); in a background round from the round's GraphQL query when
    it holds it (`pullbatch.ref`, ADR-809 section 3)."""
    batched = await pullbatch.ref(github, repo, branch)
    if batched is not None:
        return batched
    found = await gitdata.tip(github, repo, branch)
    if found is None:
        raise CheckFailed("not_found", message=MISSING_BASE)
    return found


async def _merge_base(github: GitHubClient, repo: str, base: str, head: str) -> str:
    """The merge base of two commits, from the commit graph (`gitdata.merge_base`), else from GitHub's comparison."""
    try:
        found = await gitdata.merge_base(github, repo, base, head)
    except gitdata.Unavailable:
        return await _compared(github, repo, base, head)
    if found is None:
        raise CheckFailed("merge_unsupported", message=NO_HISTORY)
    return found


async def _compared(github: GitHubClient, repo: str, base: str, head: str) -> str:
    try:
        answer = await github.request("GET", f"/repos/{repo}/compare/{base}...{head}")
    except GitHubError as error:
        if error.kind == "not_found":
            raise CheckFailed("merge_unsupported", message=NO_HISTORY) from None
        raise
    return ops.text(ops.obj(ops.obj(answer.data).get("merge_base_commit")).get("sha"), ops.SHA_RE)


async def commit_listing(github: GitHubClient, repo: str, commit: str, fmt: str) -> tuple[str, dict[str, Any]]:
    """The ID the answer names and the recursive listing of `commit`'s tree: from the commit's trees, which come over
    the Git protocol and are kept (`gitdata.listings`), else `GET /repos/{r}/git/trees/{commit}?recursive=1`. Asked with
    a commit, GitHub lists the commit's root tree and names the **commit** in the answer's `sha`, not the tree (seen on
    2026-12-24); the entries are the tree's. The answer is kept by the response cache like every answer of an object
    named by its SHA. An ID of another format than `fmt` is an invalid answer (`upstream_error`)."""
    await gitdata.listings(github, repo, [commit])
    raw = await gitdata.kept(github, repo, commit)
    if raw is None:
        data = (await github.request("GET", gitdata.listing_path(repo, commit), params=LISTING_QUERY)).data
    else:
        data = await bulkio.run(json.loads, raw)
    listing = ops.obj(data)
    named = ops.text(listing.get("sha"), ops.SHA_RE)
    if gitobj.object_format(named) != fmt:
        raise ops.invalid()
    return named, listing


async def commit_tree(github: GitHubClient, repo: str, commit: str, fmt: str) -> str:
    """The root tree of `commit`: the one the entries of its listing make (`commit_listing`, `listing_tree`). A listing
    GitHub cut is `size_exceeded`, without another request: no caller can use it."""
    named, listing = await commit_listing(github, repo, commit, fmt)
    items = listed_entries(listing)
    if items is None:
        raise OperationFailed("size_exceeded", message=TREE_TOO_LARGE)
    return await listing_tree(named, items, commit, fmt)


async def listing_tree(named: str, items: list[Any], commit: str, fmt: str) -> str:
    """The tree the complete listing `items` of `commit` makes, every subtree as listed (`gitobj.listing_root`, in the
    `bulkio` pool). Entries that make none are an invalid answer (`upstream_error`), and so is an answer that names
    (`named`) neither the commit, as GitHub does, nor that tree."""
    try:
        root = await bulkio.run(gitobj.listing_root, items, fmt)
    except ValueError:
        raise ops.invalid() from None
    if named not in {commit.lower(), root}:
        raise ops.invalid()
    return root


def listed_entries(listing: Mapping[str, Any]) -> list[Any] | None:
    """The entries of a recursive listing (member `tree`), None when GitHub cut it (`truncated` true). GitHub names
    `truncated` in every listing: one whose `truncated` is no boolean or whose `tree` is no list is an invalid answer
    (`upstream_error`), never taken as a complete listing."""
    truncated, items = listing.get("truncated"), listing.get("tree")
    if truncated is True:
        return None
    if truncated is not False or not isinstance(items, list):
        raise ops.invalid()
    return items


async def tree_files(github: GitHubClient, repo: str, commit: str, fmt: str | None = None) -> Files:
    """The leaf entries of a commit's tree (`size_exceeded` when GitHub truncates the listing). `fmt` is the
    repository's object format, taken from the operation's anchor (the pull request's or branch's head); a commit, tree
    or entry ID of another format - from separate answers of GitHub - is an invalid answer (`upstream_error`)."""
    if fmt is None:
        fmt = gitobj.object_format(commit)
    elif gitobj.object_format(commit) != fmt:
        raise ops.invalid()
    _named, listing = await commit_listing(github, repo, commit, fmt)
    items = listed_entries(listing)
    if items is None:
        raise OperationFailed("size_exceeded", message=TREE_TOO_LARGE)
    try:
        return gitobj.flatten(items, fmt)
    except ValueError:
        raise ops.invalid() from None


def executables(files: Mapping[str, tuple[str, str]]) -> frozenset[str]:
    """The paths of `workspace_view(files)` whose mode is `100755`: their import keeps the execute bit (HOT-62)."""
    return frozenset(
        path for path, (mode, _sha) in files.items() if mode == gitobj.EXEC_MODE and not tarsafe.protected(path)
    )


def mode_changes(modes: Mapping[str, str | None], head: Mapping[str, tuple[str, str]]) -> list[str]:
    """The workspace files (`path -> mode` of an export) whose mode differs from the head's regular file (HOT-62); none
    when the export named no modes (a guest before HOT-62)."""
    if any(mode is None for mode in modes.values()):
        return []
    return sorted(
        path
        for path, mode in modes.items()
        if path in head and head[path][0] in gitobj.REGULAR_MODES and head[path][0] != mode
    )


def workspace_view(files: Mapping[str, tuple[str, str]]) -> dict[str, str]:
    """`path -> blob` of the regular files a checkout puts into the workspace (no links, no protected names)."""
    return {
        path: sha for path, (mode, sha) in files.items() if mode in gitobj.REGULAR_MODES and not tarsafe.protected(path)
    }


async def _export(request: PrecheckRequest, repo: str, scratch: Path, fmt: str) -> snapshot.Snapshot | None:
    """One export of the repository directory into `scratch` with blob SHAs of the object format `fmt` (None when the
    directory does not exist)."""
    context = request.context
    try:
        guest = await snapshot.guest_for(snapshot.env_of(context), request.session)
        async with guest:
            return await snapshot.take(guest, request.session.id, checkout.directory(repo), None, scratch, fmt=fmt)
    except snapshot.NoGuest:
        raise CheckFailed("not_found", message="The session has no VM on this device.") from None
    except GuestRefused as error:
        if error.error == "not_found":
            return None
        raise CheckFailed(snapshot.guest_code(error)[0], message="The workspace export failed.") from None
    except GuestError as error:
        raise CheckFailed(snapshot.guest_code(error)[0], message="The workspace export failed.") from None
    except snapshot.TooLarge:
        raise CheckFailed("size_exceeded", message="The workspace export is too large.") from None
    except snapshot.SnapshotInvalid:
        raise CheckFailed("upstream_error", message="The workspace export was not valid.") from None


async def _exported(
    request: PrecheckRequest, repo: str, fmt: str
) -> tuple[dict[str, str], list[str], dict[str, str | None]]:
    """`(path -> blob, skipped paths, path -> mode)` of the repository directory in the workspace (empty when it does
    not exist); skipped are links, special and unreadable files and protected names the session created there. The
    exported contents stay in the operation's scratch directory (`blobs/`): the executor takes the head's files from
    there instead of downloading the repository again (HOT-43); `snapshot.sweep` removes them when it never runs."""
    context, op_id = request.context, request.operation.id
    await bulkio.run(snapshot.sweep, context)
    scratch = await bulkio.run(snapshot.fresh, context, op_id, request.session.task_id)
    try:
        snap = await _export(request, repo, scratch, fmt)
    except BaseException:
        await bulkio.run(snapshot.remove, context, op_id)
        raise
    if snap is None:
        await bulkio.run(snapshot.remove, context, op_id)
        return {}, [], {}
    files = {path: found.blob for path, found in snap.files.items() if not tarsafe.protected(path)}
    skipped = [str(item["path"]) for item in snap.skipped] + sorted(set(snap.files) - set(files))
    modes = {path: snap.files[path].mode for path in files}
    await bulkio.run(save_workspace, scratch, files, modes)
    return files, skipped, modes


WORKSPACE = "workspace.json"
"""The pre-check's export as `path -> blob` in the scratch directory: the executor imports only what the merge
changes against it (HOT-52 stage 4)."""


@dataclass(frozen=True)
class Workspace:
    """What the pre-check's export found: `path -> blob` and the paths whose mode is `100755` (HOT-62)."""

    files: dict[str, str]
    executable: frozenset[str]


def save_workspace(scratch: Path, files: Mapping[str, str], modes: Mapping[str, str | None]) -> None:
    executable = sorted(path for path, mode in modes.items() if mode == gitobj.EXEC_MODE)
    data = {"files": dict(files), "executable": executable}
    sealfile.write_bytes(scratch / WORKSPACE, json.dumps(data, sort_keys=True).encode("utf-8"))


def load_workspace(scratch: Path) -> Workspace | None:
    try:
        data = json.loads(sealfile.read_bytes(scratch / WORKSPACE).decode("utf-8"))
        files, executable = data["files"], data["executable"]
    except (OSError, ValueError, TypeError, KeyError):
        return None
    if not isinstance(files, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in files.items()):
        return None
    if not isinstance(executable, list) or not all(isinstance(path, str) for path in executable):
        return None
    return Workspace(files, frozenset(executable))


async def _contains(github: GitHubClient, repo: str, head: str, commit: str) -> bool:
    """Whether `commit` is the head or an ancestor of it, from the commit graph (`gitdata.contains`), else from GitHub's
    comparison."""
    try:
        return await gitdata.contains(github, repo, head, commit)
    except gitdata.Unavailable:
        pass
    try:
        answer = await github.request("GET", f"/repos/{repo}/compare/{commit}...{head}")
    except GitHubError as error:
        if error.kind == "not_found":
            return False
        raise
    return ops.obj(answer.data).get("status") in ("ahead", "identical")


async def _pushed(github: GitHubClient, repo: str, head: str, known: merge_prep.Known) -> bool:
    """A committed snapshot is safe to replace once its commit is on the pull request's head or on the branch it was
    committed to (pushed there)."""
    commit = str(known.commit)
    if await _contains(github, repo, head, commit):
        return True
    tip = None if known.branch is None else await gitdata.tip(github, repo, known.branch)
    return tip is not None and await _contains(github, repo, tip, commit)


async def _protect(request: PrecheckRequest, github: GitHubClient, repo: str, pull: Mapping[str, str]) -> None:
    """The workspace protection (module docstring, step 3)."""
    files, skipped, modes = await _exported(request, repo, gitobj.object_format(pull["head_sha"]))
    if skipped:
        raise _dirty(sorted(skipped))
    if not files:
        return
    try:
        head = await tree_files(github, repo, pull["head_sha"])
    except OperationFailed as failed:
        raise CheckFailed(failed.code, message=failed.message) from None
    view = workspace_view(head)
    # only artefacts the head does not track are left out: a tracked one is a normal file (review of HOT-43)
    current = merge_prep.digest(files.items(), view)
    async with store_session(request.context.pool) as conn:
        kept = await checkout.modes_kept(conn, request.session.id, repo)
        known = await merge_prep.remembered(conn, request.session.id, checkout.directory(repo))
    # in a directory that holds git's modes a mode differing from the head's is a change as well (HOT-62)
    moved = set(mode_changes(modes, head)) if kept else set()
    if current == merge_prep.digest(view.items(), view) and not moved:
        return
    # the remembered state of such a directory names its execute bits as well, so a committed `chmod` that is not
    # pushed yet reaches the push check like any other committed change
    executable = frozenset(path for path, mode in modes.items() if mode == gitobj.EXEC_MODE) if kept else frozenset()
    if known is not None and merge_prep.matches(files, known, executable):
        # a fork's head: the task's commits and its branch are in the fork (`github.commit` wrote them there)
        if known.commit is None or await _pushed(github, pull.get("fork", repo), pull["head_sha"], known):
            return
        raise CheckFailed("workspace_dirty", message=UNPUSHED)
    differ = {path for path in set(files) | set(view) if files.get(path) != view.get(path)} | moved
    raise _dirty(sorted(differ - artefacts.untracked(differ, view)))


async def check(request: PrecheckRequest) -> PrecheckResult:
    repo, number = str(request.params["repo"]), int(request.params["number"])
    async with access.client(request) as github:
        # `access.writable` in two parts, so a failure of `GET /repos/{r}` names that request (module docstring), and
        # the head's place is known before the way of a write
        async with _named(request, github, "GET", f"/repos/{repo}"):
            info = await access.repository(github, repo)
        async with _named(request, github, "GET", f"/repos/{repo}/pulls/{number}"):
            pull = await _pull(github, repo, number)
        if "fork" not in pull:
            await writes_here(github, repo, info, number)
        routed = await fork.route(github, repo, info)
        if "fork" in pull:
            await _own_fork(request, routed, pull)
        if protected(pull["head_ref"], request.settings.protected_branches):
            raise CheckFailed("branch_protected", message="The head branch of the pull request is protected.")
        async with _named(request, github, "GET", _ref_path(repo, pull["base_ref"])):
            tip = await _tip(github, repo, pull["base_ref"])
        async with _named(request, github, "GET", f"/repos/{repo}/compare/{tip}...{pull['head_sha']}"):
            merge_base = await _merge_base(github, repo, tip, pull["head_sha"])
        up_to_date = merge_base == tip
        if not up_to_date and not request.params.get("discard", False):
            try:
                await _protect(request, github, repo, pull)
            except BaseException:
                await bulkio.run(snapshot.remove, request.context, request.operation.id)
                raise
    modes = await checkout.keeps_modes(request)
    data = {**pull, "base_sha": tip, "merge_base_sha": merge_base, "up_to_date": up_to_date, "modes": modes}
    return PrecheckResult(data=data)


# -- executor ------------------------------------------------------------------------------------------------------


@dataclass
class Store:
    """Contents by blob SHA in `<scratch>/blobs` (each written once, always checked against its SHA); `fmt` is the
    repository's object format (`gitobj`), the format of every SHA the store computes."""

    root: Path
    known: set[str] = field(default_factory=set)
    fmt: str = gitobj.SHA1

    def __post_init__(self) -> None:
        self.root.mkdir(mode=0o700, exist_ok=True)
        # the contents the pre-check's export stored here (`snapshot.read_export`, each checked against its SHA)
        self.known |= {path.name for path in self.root.iterdir() if ops.SHA_RE.fullmatch(path.name)}

    def path(self, sha: str) -> Path:
        return self.root / sha

    def put(self, data: bytes) -> str:
        sha = gitobj.blob_sha(data, self.fmt)
        if sha not in self.known:
            sealfile.write_bytes(self.path(sha), data)
            self.known.add(sha)
        return sha

    def read(self, sha: str) -> bytes:
        return sealfile.read_bytes(self.path(sha))

    def size(self, sha: str) -> int:
        return sealfile.plain_size(self.path(sha))


def _take(store: Store, plain: Path, wanted: set[str]) -> None:
    """Store every member of a plain tar whose content has a wanted blob SHA (checked while it is copied)."""
    with sealfile.open_read(plain) as source:
        for entry in tarsafe.entries(source, limits=checkout.CONTENT_LIMITS, links="refuse", compressed=False):
            if entry.reader is None:
                continue
            temporary = store.root / ".incoming"
            with sealfile.open_write(temporary) as out:
                sha = _copy(entry.reader, entry.size, out, store.fmt)
            if sha in wanted and sha not in store.known:
                os.replace(temporary, store.path(sha))
                store.known.add(sha)
            else:
                temporary.unlink()


def _copy(reader: Any, size: int, out: Any, fmt: str = gitobj.SHA1) -> str:
    digest = gitobj.hasher(fmt)
    digest.update(f"blob {size}\0".encode("ascii"))

    def write(chunk: bytes) -> None:
        digest.update(chunk)
        out.write(chunk)

    tarsafe.copy_exact(reader, size, write)
    return str(digest.hexdigest())


async def _archive(
    github: GitHubClient, repo: str, sha: str, scratch: Path, mirror: gitmirror.Reads | None = None
) -> Path:
    """The plain tar of a commit in the scratch directory (`archives.plain`)."""
    return (await archives.plain(github, repo, sha, snapshot.repository(scratch) / f"{sha}.tar", mirror=mirror)).path


async def blob(github: GitHubClient, repo: str, sha: str) -> bytes:
    answer = await github.request("GET", objects.blob_path(repo, sha))
    data = ops.obj(answer.data)
    try:
        content = (
            base64.b64decode(str(data.get("content", "")), validate=False) if data.get("encoding") == "base64" else None
        )
    except binascii.Error:
        content = None
    if content is None or not ops.SHA_RE.fullmatch(sha) or gitobj.blob_sha(content, gitobj.object_format(sha)) != sha:
        raise ops.invalid()
    return content


@dataclass
class Outcome:
    result: dict[str, tuple[str, str]]
    conflicts: dict[str, str]
    sides: dict[str, dict[str, list[str] | None]]
    markers: dict[str, list[str]]


def _entry(value: tuple[str, str] | None) -> list[str] | None:
    return None if value is None else [value[0], value[1]]


def mode_of(o: tuple[str, str] | None, a: tuple[str, str], b: tuple[str, str]) -> str:
    """The mode of a file merged line by line: the one of the side that changed it, else the head's."""
    return b[0] if o is not None and a[0] == o[0] else a[0]


def one_mode(o: tuple[str, str] | None, a: tuple[str, str], b: tuple[str, str]) -> bool:
    """Whether the modes of the sides decide `mode_of`: they are equal, or only one side changed it."""
    return a[0] == b[0] or (o is not None and o[0] in (a[0], b[0]))


def resolve(plan: merge3.Plan, o: Files, a: Files, b: Files, *, store: Store, labels: merge3.Labels) -> Outcome:
    """The line merges of `plan.content` and the sides of every conflict without markers (module docstring)."""
    out = Outcome(dict(plan.result), dict(plan.conflicts), {}, {})
    for path in plan.content:
        ours, theirs, base = a[path], b[path], o.get(path)
        hidden = tarsafe.protected(path)
        texts = [sha for sha in (ours[1], theirs[1], None if base is None else base[1]) if sha is not None]
        if all(store.size(sha) <= merge3.TEXT_LIMIT and merge3.is_text(store.read(sha)) for sha in texts):
            merged, conflicted = merge_lists.merge_text(
                None if base is None else store.read(base[1]),
                store.read(ours[1]),
                store.read(theirs[1]),
                labels,
                rows=one_mode(base, ours, theirs),
            )
            if not conflicted:
                out.result[path] = (mode_of(base, ours, theirs), store.put(merged))
                continue
            if not hidden:
                out.result[path] = (mode_of(base, ours, theirs), store.put(merged))
                out.conflicts[path] = "content"
                known = merge3.marker_lines(store.read(ours[1])) | merge3.marker_lines(store.read(theirs[1]))
                out.markers[path] = sorted(line.decode("latin-1") for line in known)
                continue
        out.conflicts[path] = "protected" if hidden else "binary"
    for path, kind in out.conflicts.items():
        if kind != "content":
            out.sides[path] = {"head": _entry(a.get(path)), "base": _entry(b.get(path))}
    return out


def _needed(plan: merge3.Plan, o: Files, a: Files, b: Files) -> set[str]:
    wanted = set(workspace_view(plan.result).values())
    for path in plan.content:
        wanted |= {a[path][1], b[path][1]}
        if path in o:
            wanted.add(o[path][1])
    return wanted


def write_changes(
    target: Path,
    files: Mapping[str, str],
    before: Workspace,
    store: Store,
    executable: frozenset[str] = frozenset(),
) -> int:
    """The tar of `files/import?changes=true` (`agent_guest.files.import_changes`): the list of what the workspace
    holds now (`before`) for every path the merge writes or deletes, then the written files - a changed content or a
    changed execute bit (HOT-62), the `executable` ones `0700`; their number."""
    written = sorted(
        path
        for path, sha in files.items()
        if before.files.get(path) != sha or (path in executable) != (path in before.executable)
    )
    deleted = sorted(set(before.files) - set(files))
    expect = {path: before.files.get(path) for path in [*written, *deleted]}
    listing = json.dumps({"expect": expect, "delete": deleted}, sort_keys=True).encode("utf-8")
    with sealfile.open_write(target) as raw, tarfile.open(fileobj=raw, mode="w|", format=tarfile.PAX_FORMAT) as out:
        out.addfile(tarsafe.member_info(CHANGES, "file", len(listing)), io.BytesIO(listing))
        for path in written:
            data = store.read(files[path])
            info = tarsafe.member_info(path, "file", len(data), executable=path in executable)
            out.addfile(info, io.BytesIO(data))
    return len(written)


CHANGES = ".agent-import-changes.json"
"""The first member of an import of changes (`agent_guest.files.CHANGES`)."""


async def import_merged(
    ctx: OperationContext,
    repo: str,
    scratch: Path,
    files: Mapping[str, str],
    store: Store,
    *,
    executable: frozenset[str] = frozenset(),
) -> dict[str, int]:
    """The merged workspace files into the workspace (HOT-52 stage 4): only what differs from the pre-check's export
    when there was one - the files the base brought, not the whole tree again - else, or when the guest does not
    take it (an older guest, a workspace changed since the pre-check at a path the merge names), the whole tree. The
    counts are the tree's. Unlike the whole tree, an import of changes leaves what the merge does not name as the
    session has it (ADR-414 section 4)."""
    target = checkout.directory(repo)
    before = await bulkio.run(load_workspace, scratch)
    if before is not None:
        packed = scratch / "changes.tar"
        await bulkio.run(write_changes, packed, files, before, store, executable)
        try:
            await checkout.import_tar(ctx, target, packed, changes=True)
        except checkout.ChangesRefused:
            pass
        else:
            total = await bulkio.run(lambda: sum(store.size(sha) for sha in files.values()))
            return {"files": len(files), "bytes": total}
    packed = scratch / "import.tar"
    await bulkio.run(write_import, packed, files, store, executable)  # the guest's import limits apply
    return await checkout.import_tar(ctx, target, packed)


def write_import(
    target: Path, files: Mapping[str, str], store: Store, executable: frozenset[str] = frozenset()
) -> None:
    """The plain tar of the merged workspace files (`path -> blob`): directories first, files `0600`, the `executable`
    ones `0700` (HOT-62)."""
    directories = sorted(
        {"/".join(path.split("/")[:depth]) for path in files for depth in range(1, path.count("/") + 1)}
    )
    with sealfile.open_write(target) as raw, tarfile.open(fileobj=raw, mode="w|", format=tarfile.PAX_FORMAT) as out:
        for name in directories:
            out.addfile(tarsafe.member_info(name, "dir", 0))
        for path in sorted(files):
            data = store.read(files[path])
            info = tarsafe.member_info(path, "file", len(data), executable=path in executable)
            out.addfile(info, io.BytesIO(data))


async def _read_blobs(github: GitHubClient, repo: str, shas: list[str], store: Store) -> None:
    """The contents of `shas` (`blob`: kept answers, `GET /git/blobs/{sha}` for the rest), at most `BLOB_PARALLEL` at
    once, each checked and stored."""
    limit = asyncio.Semaphore(BLOB_PARALLEL)

    async def one(sha: str) -> None:
        async with limit:
            content = await blob(github, repo, sha)
        await bulkio.run(store.put, content)  # off the event loop's thread (HOT-52)

    await asyncio.gather(*(one(sha) for sha in shas))


async def _fetched(github: GitHubClient, repo: str, wanted: set[str], store: Store) -> bool:
    """Store the wanted contents still missing that one Git fetch or an earlier operation's kept answer gives
    (`objects.fetch`); whether that was any. None is tried while more than `MAX_BLOB_READS` are missing: an archive
    comes first."""
    missing = wanted - store.known
    if not missing or len(missing) > MAX_BLOB_READS:
        return False
    await objects.fetch(github, repo, missing)
    held = sorted(sha for sha in missing if github.holds(objects.blob_path(repo, sha), {}))
    await _read_blobs(github, repo, held, store)
    return bool(held)


class TooManyBlobs(Exception):
    """More than `MAX_BLOB_READS` contents are still missing after the archives."""


async def fill(
    github: GitHubClient,
    repo: str,
    commits: tuple[str, ...],
    *,
    wanted: set[str],
    store: Store,
    mirror: gitmirror.Reads | None = None,
) -> str:
    """Fill `store` with every wanted content; the way it took (`source` of the log line, HOT-43, HOT-52).

    The pre-check's export already holds the head's files (the workspace equals the head or a pushed state of it), so
    usually only what the base changed is missing. Up to `MAX_BLOB_READS` missing contents come with one Git fetch that
    costs no request against the account's quota (`_fetched`, `objects.fetch`). Only when that brings too few, or more
    are missing: while more than `BLOB_READS_CHEAP` are missing the archives of `commits` in order (`archives.plain`:
    one request each, from the Git `mirror` first when there is one), then the rest one by one (`GET /git/blobs`, each a
    request; at most `MAX_BLOB_READS`, else `TooManyBlobs`)."""
    source = "local"
    if await _fetched(github, repo, wanted, store):
        source = "fetch"
    for sha in commits:
        if len(wanted - store.known) <= BLOB_READS_CHEAP:
            break
        source = "archive"
        plain = await _archive(github, repo, sha, store.root.parent, mirror)
        await bulkio.run(_take, store, plain, wanted)
        await bulkio.run(plain.unlink)
        await _fetched(github, repo, wanted, store)
    missing = sorted(wanted - store.known)
    if len(missing) > MAX_BLOB_READS:
        raise TooManyBlobs
    if missing:
        await _read_blobs(github, repo, missing, store)
        source = "blobs" if source in ("local", "fetch") else source
    return source


async def _contents(
    github: GitHubClient,
    repo: str,
    data: Mapping[str, Any],
    *,
    wanted: set[str],
    store: Store,
    mirror: gitmirror.Reads | None = None,
) -> str:
    """`fill` with the base's archive first (what is missing is mostly what the base changed), then the head's."""
    commits = (data["base_sha"], data["head_sha"])
    try:
        return await fill(github, repo, commits, wanted=wanted, store=store, mirror=mirror)
    except TooManyBlobs:
        raise OperationFailed("size_exceeded", message=TOO_MANY_BLOBS) from None


def line_writer(context: Any) -> Callable[[str], None] | None:
    """A writer of one line into the daemon's log stream (`context.log`) for a pre-check, which has no session
    environment (FIX-03, `Progress`); None without one."""
    stream = getattr(context, "log", None)
    if stream is None:
        return None

    def write(text: str) -> None:
        stream.write(f"{text}\n")
        stream.flush()

    return write


class Progress:
    """Phase lines of one `github.merge_base` in the runner log (`runner.github merge_base_phase ...`): the phase,
    the milliseconds since the start and a count, so a slow merge shows where its time goes. A pre-check, which has no
    session environment, names its operation, its log writer and what it is (`what`; FIX-03: the commit pre-check,
    `runner.github commit_phase ...`)."""

    def __init__(
        self,
        ctx: OperationContext | None = None,
        *,
        what: str = "merge_base",
        operation_id: str = "",
        log: Callable[[str], None] | None = None,
    ) -> None:
        self.log = ctx.env.log if ctx is not None else log
        self.operation_id = ctx.operation.id if ctx is not None else operation_id
        self.what = what
        self.started = time.monotonic()
        self.phases: list[str] = []

    def elapsed_ms(self) -> int:
        return int((time.monotonic() - self.started) * 1000)

    def phase(self, name: str, **counts: object) -> None:
        detail = "".join(f" {key}={value}" for key, value in counts.items())
        self.phases.append(f"{name}:{self.elapsed_ms()}")
        if self.log is not None:
            self.log(
                f"runner.github {self.what}_phase operation_id={self.operation_id} phase={name}"
                f" elapsed_ms={self.elapsed_ms()}{detail}"
            )


async def _upload_hidden(
    github: GitHubClient,
    repo: str,
    result: Mapping[str, tuple[str, str]],
    trees: tuple[Files, Files],
    store: Store,
    *,
    fmt: str,
) -> None:
    """Upload the merged blobs of entries the workspace never holds (a protected text merged at blob level): the
    merge commit takes them from the preparation, not from the workspace (`merge_commit`). They go in one push under a
    temporary ref (`gitsend.held`), else one by one over REST; either way no ref holds them until the merge commit
    does."""
    known = {sha for tree in trees for _, sha in tree.values()}
    new = sorted({sha for path, (_, sha) in result.items() if tarsafe.protected(path) and sha not in known})
    if not new:
        return
    contents = {sha: await bulkio.run(store.read, sha) for sha in new}
    tree = gitobj.tree_content([(gitobj.FILE_MODE, sha, sha) for sha in new], fmt)
    sent = [*(("blob", content) for content in contents.values()), ("tree", tree)]
    async with gitsend.held(github, repo, gitobj.object_sha("tree", tree, fmt), sent, []) as failed:
        pass
    if failed is not None:
        for sha, content in contents.items():
            body = {"content": base64.b64encode(content).decode("ascii"), "encoding": "base64"}
            answer = await github.request("POST", f"/repos/{repo}/git/blobs", body=body)
            if ops.obj(answer.data).get("sha") != sha:
                raise OperationFailed("tree_mismatch", message="GitHub stored a blob with another SHA.")


def _result(
    params: Mapping[str, Any], data: Mapping[str, Any], conflicts: Mapping[str, str], imported: Mapping[str, int]
) -> dict[str, Any]:
    listed = [{"path": path, "kind": conflicts[path]} for path in sorted(conflicts)[:MAX_CONFLICTS_LISTED]]
    # GitHub's ID of the head's repository, as the pre-check's read of the pull request named it
    named = {"head_repo_id": data["head_repo_id"]} if data.get("head_repo_id") is not None else {}
    return {
        **named,
        "repo": str(params["repo"]),
        "number": int(params["number"]),
        "branch": data["head_ref"],
        "base": data["base_ref"],
        "head_sha": data["head_sha"],
        "base_sha": data["base_sha"],
        "merge_base_sha": data["merge_base_sha"],
        "up_to_date": bool(data["up_to_date"]),
        "conflicts": listed,
        "conflicts_total": len(conflicts),
        "dir": checkout.directory(str(params["repo"])),
        "files": imported["files"],
        "bytes": imported["bytes"],
    }


@dataclass
class Merged:
    a: Files
    b: Files
    outcome: Outcome
    files: dict[str, str]
    imported: dict[str, int]


@dataclass
class Computed:
    """The merge before its import: the head's and the base's trees, the outcome, the workspace files, the scratch
    directory with the pre-check's export (`import_merged`), the blob store and the files with the execute bit."""

    a: Files
    b: Files
    outcome: Outcome
    files: dict[str, str]
    scratch: Path
    store: Store
    executable: frozenset[str]


async def _compute(
    ctx: OperationContext, github: GitHubClient, progress: Progress, mirror: gitmirror.Reads
) -> Computed:
    """Trees, contents and line merges (module docstring), with phase lines; within the limit. The tar to import is
    written after it (`import_merged`)."""
    params, data = ctx.params, ctx.data
    repo = str(params["repo"])
    fmt = gitobj.object_format(data["head_sha"])
    await gitdata.listings(github, repo, [data["merge_base_sha"], data["head_sha"], data["base_sha"]])  # one fetch
    o = await tree_files(github, repo, data["merge_base_sha"], fmt)
    a = await tree_files(github, repo, data["head_sha"], fmt)
    b = await tree_files(github, repo, data["base_sha"], fmt)
    plan = await bulkio.run(merge3.merge_entries, o, a, b)
    progress.phase("trees", files=len(a), content=len(plan.content))
    await bulkio.run(snapshot.sweep, ctx.context)
    scratch = snapshot.scratch_dir(ctx.context, ctx.operation.id)
    # the pre-check's export, when there was one
    await bulkio.run(snapshot.ensure, ctx.context, ctx.operation.id, ctx.session.task_id)
    store = await bulkio.run(Store, scratch / "blobs", set(), gitobj.object_format(data["head_sha"]))
    wanted = await bulkio.run(_needed, plan, o, a, b)  # a walk of the whole merged tree
    local = len(wanted & store.known)
    source = await _contents(github, repo, data, wanted=wanted, store=store, mirror=mirror)
    progress.phase("contents", wanted=len(wanted), local=local, source=source)
    labels = merge3.Labels(data["head_ref"], data["base_ref"])
    outcome = await bulkio.run(lambda: resolve(plan, o, a, b, store=store, labels=labels))
    files = workspace_view(outcome.result)
    # written where the merge commit goes: the fork of a fork's head (`check`)
    await _upload_hidden(github, str(data.get("fork", repo)), outcome.result, (a, b), store, fmt=fmt)
    progress.phase("merged", conflicts=len(outcome.conflicts))
    return Computed(a, b, outcome, files, scratch, store, executables(outcome.result))


async def _merge(ctx: OperationContext, github: GitHubClient, progress: Progress, mirror: gitmirror.Reads) -> Merged:
    """`_compute` within `LIMIT_S`, then the import outside it: a time limit never ends a started import, which would
    leave the workspace changed without the preparation and the digest that make it clean (review of HOT-43)."""
    repo = str(ctx.params["repo"])
    try:
        try:
            async with asyncio.timeout(LIMIT_S):
                found = await _compute(ctx, github, progress, mirror)
        except TimeoutError:
            progress.phase("timed_out")
            raise OperationFailed("timeout", message=TIMED_OUT) from None
        imported = await import_merged(ctx, repo, found.scratch, found.files, found.store, executable=found.executable)
        progress.phase("imported", files=imported["files"])
    except tarsafe.UnsafeArchive as error:
        code = "upstream_error" if error.code == "archive_invalid" else error.code
        raise OperationFailed(code, message="The repository archive was refused.") from None
    except snapshot.TooLarge:
        raise OperationFailed("size_exceeded", message=checkout.TOO_LARGE) from None
    finally:
        await bulkio.run(snapshot.remove, ctx.context, ctx.operation.id)
    return Merged(found.a, found.b, found.outcome, found.files, imported)


async def merge_base(ctx: OperationContext, github: GitHubClient) -> dict[str, Any]:
    params, data = ctx.params, ctx.data
    repo = str(params["repo"])
    if data["up_to_date"]:
        await bulkio.run(snapshot.remove, ctx.context, ctx.operation.id)
        return _result(params, data, {}, {"files": 0, "bytes": 0})
    progress = Progress(ctx)
    progress.phase("started")
    mirror = gitmirror.reads(ctx, github)
    merged = await _merge(ctx, github, progress, mirror)
    a, outcome, files, imported = merged.a, merged.outcome, merged.files, merged.imported
    changed = {
        path: _entry(outcome.result.get(path))
        for path in set(outcome.result) | set(a)
        if outcome.result.get(path) != a.get(path)
    }
    prep = merge_prep.Prep(
        ctx.operation.id,
        ctx.session.id,
        repo,
        int(params["number"]),
        data["head_ref"],
        data["head_sha"],
        data["base_sha"],
        data["merge_base_sha"],
        changed,
        outcome.conflicts,
        outcome.sides,
        outcome.markers,
        merge_prep.PENDING,
        None,
    )
    async with store_session(ctx.context.pool) as conn:
        await merge_prep.save(conn, prep)
        # with the merged execute bits where the guest keeps them (HOT-62), as `github.checkout` remembers them
        executable = executables(outcome.result) if data.get("modes") is True else frozenset()
        known = merge_prep.known_of(files, executable=executable)
        await merge_prep.remember(conn, ctx.session.id, checkout.directory(repo), known)
    ctx.env.log(
        f"runner.github merge_base operation_id={ctx.operation.id} conflicts={len(outcome.conflicts)}"
        f" changed={len(changed)} elapsed_ms={progress.elapsed_ms()} phases={','.join(progress.phases)}"
    )
    return {**_result(params, data, outcome.conflicts, imported), **mirror.result()}


execute = ops.executor(merge_base)
