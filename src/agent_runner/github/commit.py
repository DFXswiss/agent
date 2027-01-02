"""`github.commit` (05-runner.md sections 12 step 3 and 12.1, 03-api.md section 9, ADR-015): a commit of exactly one
workspace snapshot through the Git Data API, with blob and tree SHAs computed locally; no ref update.

Pre-check (before the dedupe tag, so the snapshot decides the dedupe fields):

1. `GET /repos/{r}` (access); the parent = the head of `branch` at GitHub now (`GET /repos/{r}/git/ref/heads/{b}`),
   or - when the branch does not exist - the commit of the session's latest checkout of the repository
   (`checkout.base_sha`; none -> `not_found`). Outside a merge commit the head must be a commit the workspace
   directory stands on (`on_base`: its newest checkout or pushed commit, or an own commit made on it and not pushed
   yet, `gittree.stands_on`), else `non_fast_forward` naming both commits, with or without `paths`: the plan below is
   the workspace against the head, so a head moved past it would be undone - also the head of `github.rebase`, until
   a checkout of it, the next step the refusal names; while the runner recorded none
   of them the commit goes on as before, with the log line `commit_base_unknown`. A merge commit's workspace stands on
   its preparation's head, and the commit acts with the preparation's identity (`identity.resolve`, #2596):
   `merge_outdated` with `MERGE_NOT_PREPARED` when the session has no pending preparation for the branch, with
   `MERGE_MOVED` when the branch is not at the preparation's head where the commit goes. The merge commit of a head in
   the repository itself never goes to a fork (`_merge_here`, `identity.WriterNeeded`).
   `GET /repos/{r}/git/trees/{parent}?recursive=1` -> its tree (the one the listed entries make, every subtree as
   listed, `gitobj.listing_root`; GitHub names the commit in the answer's `sha`, and one that is neither the commit nor
   that tree is `upstream_error`) and the parent's files (a truncated listing is `size_exceeded`); the
   length of the parent's object ID is the repository's object format (`gitobj.object_format`: SHA-1 or SHA-256), the
   format every blob and tree SHA of the commit is computed in;
2. **one** export snapshot of `repos/<owner>/<name>` (the commit's `paths` below it) into `tmp/op-<id>`
   (`snapshot.take`);
3. the new tree (`plan`): without `paths` the snapshot is the complete set of regular files - every regular file of the
   parent missing in it is deleted; with `paths` only files at or below a listed path are compared. A build or test
   artefact the parent does not track (`artefacts.untracked`: `__pycache__/`, `*.pyc`, `node_modules/`, `.venv/`, …;
   HOT-43, ADR-352 §1) is never added; an artefact the parent tracks stays a normal file. **Modes** (HOT-62):
   a file gets the mode it has in the workspace (the export names git's `100644` or `100755` for each file), and a
   change of the mode alone is a change - a session sets or removes the execute bit with `chmod` in the workspace or
   in its work VM. For a file the parent already has, this holds while the directory holds git's modes
   (`checkout.modes_kept`: the latest import of it by the platform kept them); in a directory imported before HOT-62
   every file was written without its execute bit, so there an existing file keeps the parent's mode, and a new file
   still gets its workspace mode. A guest before HOT-62 names no modes: existing files keep the parent's mode, new
   files are `100644`. Symbolic links (`120000`) and submodules of the parent stay as they
   are (the checkout never creates them, so their absence in the workspace is no deletion), and so does every parent
   entry at or below a path the export skipped (a link, a special or unreadable file is no deletion either); a new
   file replaces a link, submodule or directory at its path. Protected names (`tarsafe.protected`: `.claude/`,
   `.mcp.json`, `CLAUDE.md`, …) are never touched: the checkout never imports them, so their parent entries stay, and
   such a file in the snapshot is left out. Changes = added, modified and deleted files;
4. checks in this order: paths of added and modified files (`ops/rules.json#/path`, `path_invalid`); at most 500 changed
   files, each changed file at most 10 MiB, together at most 50 MiB (`size_exceeded`); the deterministic secret patterns
   in every added or modified file (`secret_detected`; files that do not change are not scanned - a secret that is
   already in the parent is not added by this commit); a snapshot without any change is refused with `no_changes`
   (KOR-10: an empty tree change would reach GitHub, which answers `422`) unless `allow_empty` is true: then the commit
   keeps the parent's tree (no tree is posted) - the signed initial commit a task opens its draft pull request with
   before it writes code (docs/pull-request-lifecycle.md, "Draft publication");
5. the export is deleted and only the blobs to upload are kept (`snapshot.trim`); plan and scan run in a worker
   thread, so a large repository never blocks the daemon;
6. dedupe fields `parent_sha` and `tree_sha` (the local root tree SHA); the executor's data: parent, parent tree, tree
   SHA, the tree entries and the number of changed files.

Commit identity (KOR-47, ADR-078 sections 4 and 5; checked first, before the repository, `commit_identity`): the
pre-check runs after the resolution of the acting identity (`identity.resolved`). `committer` (an identity ID, default
the acting identity) and `author` (default the committer) must each be usable by the task owner (`identity.usable`,
ADR-628, ADR-636; `identity_forbidden`, also when the hub refuses the record with `403`; another person's own record
also raises the alarm `identity.foreign`); a record that is gone, refused or does not open with a valid `login` and
`user_id` is `identity_unavailable` (a company record whose author was revoked with the message of
`identity.unverifiable`, naming the account and the step that repairs it), and so is a token GitHub names another
account for (`GET /user`, `identity.check_account`). `co_authors` (user IDs; duplicates are refused by the formal
checks) must each be a human who instructed the task (the author of a delivered prompt stored here,
`credentials.acting.instructors`, or the person of the turn; else `identity_forbidden`) with an own primary identity
that is no copy of the operator's account (`people.account`, login and account ID only; else
`identity_unavailable`). A commit is **always
signed** (FIX-03): with the committer identity's own key, or else (FIX-02, `account_signer`) the key of another record
of the **same account** the task owner may use - the owner's primary record or a cached own or company record - whose
key is registered at that account, so GitHub verifies the commit. Without any such key the commit is refused
`identity_unavailable` (`NO_KEY`), never left unsigned. `signing:"none"` leaves it unsigned only while the workgroup's
settings allow unsigned commits (`unsigned_commits`, default false), else it is `identity_forbidden`
(`UNSIGNED_POLICY`). Both refusals name the next step: for `none` with a committer whose commits are signed, to leave
`none` out (`KEEP_SIGNED`); otherwise (`_next_step`) the record to commit with instead - one the task owner may act with
that holds a signing key and may write the repository (`identity.keyed_writer`; itself first, else through its fork) -
or what a person can do. The signer is the record whose key signs. The data keeps author and committer as `{name: login,
email: <id>+<login>@users.noreply.github.com}`, the co-authors likewise, the signing choice and the committer identity
(`signer`, to open its key at execution); never a token or key.

**Commit of a company account** (ADR-113 section 3): when the author or the committer is a company record (owner an
organization), author and committer must be the same record (`identity_forbidden`), the commit is signed with a key of
that account - the record's own or, as above (FIX-02), another record's of the same account (`signing:"none"` is
`identity_forbidden` whatever the workgroup allows; without any such key `identity_unavailable`), and the person of the
turn (`operation.actor_id`, the author of its prompt) - for a typed turn or a turn without one known person the task
owner, never the attached writer, whose name is a guess (`_turn_person`, ADR-636 point 5) - is the first co-author,
once, whether `co_authors` names that person or not (`Co-authored-by: <login> <noreply address>` of that person's own
primary identity, `people.account`). A person without such an identity - none at all, only a copy of the operator's
account, or one of the same GitHub account as the committer - is left out of the trailers, and the commit goes on: the
commit is the company account's either way, and a missing own account of the person never blocks the tasks of a company
account (Release 45). Further co-authors follow as above (a named co-author without an own identity stays
`identity_unavailable`). The pull request of such a task is opened by the same company account (the acting identity of
every `github.*` type). The operator's account used as the E-06 fallback (usable only as `identity.OPERATOR` and holding
the operator's token, `source:"operator"`; only for a person without an own account, never in a private organization) is
no company account here: its commit follows the rules above (signed, FIX-03). Any other record of the operator's
organization is one.

**Commit of a company account's GitHub App** (ADR-681 section 4): a committer in the App form (`identity.company_app`)
is a company account as above - the author is the same record (`identity_forbidden` otherwise), `signing:"none"` is
`identity_forbidden`, the person of `_turn_person` is the first co-author when that person has an own primary identity
(none: left out, never a refusal), further co-authors as above. The App counts as a signer (FIX-03): the data's
`signing` is `"github"` and no key is looked for. The executor posts `POST /repos/{r}/git/commits` with the installation
token and only `message` (with the trailers), `tree` and `parents` - **no** `author`, `committer` or `signature` - so
GitHub makes `<slug>[bot]` author and committer and signs the commit; `github.push` passes GitHub's `verification` on. A
commit writes git objects (`contents: write`); GitHub refuses `POST /git/trees` with an entry below
`.github/workflows/` to an App token without `workflows: write` (`403 Resource not accessible by integration`), so a
commit of the App whose tree entries reach there (`app.touches_workflows`) is marked `workflows` in the pre-check's
data, and the executor widens its token by `workflows: write` (`app.widened`, ADR-681 section 2); every other commit
asks for no `workflows`. The push that moves the branch to it decides its own widening.

Executor: every added or modified file is read from the snapshot and checked against its SHA. The new files and the
trees that change go to GitHub in one push over the Git protocol, which costs no request of the quota (`gitsend.held`,
ADR-370 addendum of 2026-12-26: a temporary ref outside the branches and tags, deleted again when the commit is made
or failed); then `POST /repos/{r}/git/commits` is the one counted request: only there does GitHub sign an App's
commit, take the signature of a person's and answer with its verification. When GitHub does not take the push, or does
not find the tree afterwards, the content goes over REST as before: a UTF-8 text without a NUL byte goes inline into
the tree (`content` instead of `sha`, decided per path, up to `INLINE_BYTES` per commit; ADR-798: a commit of many
files cost one request per file before); every other file is posted with `POST /repos/{r}/git/blobs` (base64), each
content once, each answer's SHA compared with the local one. Then `POST /repos/{r}/git/trees` with `base_tree` = the
parent tree, deletions (`sha: null`) first, then the files; GitHub's tree SHA must equal the local one - when GitHub
refuses a tree with inline texts (not for a moment: a retryable failure is the pipeline's) or builds another one, the
texts are posted as blobs and the tree is built again from the SHAs; a mismatch then is `tree_mismatch` (not
retryable); `POST /repos/{r}/git/commits {message, tree, parents: [parent], author, committer, signature?}` - for a
GitHub App committer only `{message, tree, parents}` (above). An identity that may only read the repository commits in
its fork (HOT-33, `fork.route` in the pre-check: the parent is the head of the branch in the fork, the fork is created
at execution when there is none yet, `fork.ensure`); the workspace directory stays the repository's and the result
names the fork (`fork`). For every committer that is no GitHub App, author and committer are sent (explicit
attribution, also for the acting identity) with one runner time (UTC, whole seconds; `signing.Person`); a GitHub App's
commit sends neither, GitHub sets `<slug>[bot]`. The co-authors follow the message as `Co-authored-by: <login>
<email>` trailer lines after one blank line (a message that ends with a line feed gets one more, one that does not
gets two) and the trailers end with a line feed (`full_message`). With `signing:"key"` the committer identity's seed
signs exactly the commit object GitHub stores (`signing.commit_text`) and the armoured SSH signature is sent as
`signature`; a key that is gone or not valid then is `identity_unavailable`. Result `{commit_sha, parent_sha,
tree_sha, files_changed}`. The log line `commit_blobs` names the way of the content (`way`) and counts the blobs the
commit posted by why (`binary`, `large`, `fallback`; never a path or content). The listing of the new commit's tree is
kept, built from the parent's kept listing (`own_listing`, ADR-2032): a
commit on it reads no tree at GitHub, and without a whole kept listing it reads GitHub as before. The commit's tree is
recorded for checkpoints (`gittree.record_commit`; from the parent's listing at GitHub when the runner has no tree of
the parent, else unknown, `_record`). The scratch directory is removed when the operation ends, kept after a retryable
failure for the next attempt; the snapshot never leaves the device except as these objects.
"""

from __future__ import annotations

import base64
import json
from collections import Counter
from collections.abc import Awaitable, Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from agent_runner import bulkio
from agent_runner.contexts import gittree
from agent_runner.credentials import acting, identities
from agent_runner.credentials.cache import RecordRefused
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.github import (
    access,
    app,
    artefacts,
    branch_home,
    checkout,
    fork,
    gitdata,
    gitmirror_sessions,
    gitobj,
    gitsend,
    identity,
    merge3,
    merge_base,
    merge_commit,
    merge_prep,
    objects,
    ops,
    people,
    signing,
    snapshot,
    tarsafe,
    text_gate,
    vendor_names,
)
from agent_runner.github.client import GitHubClient, GitHubError, refused_here
from agent_runner.guestlink.errors import GuestError
from agent_runner.operations.extensions import (
    CheckFailed,
    OperationContext,
    OperationFailed,
    PrecheckRequest,
    PrecheckResult,
)
from agent_runner.operations.rules import COMMIT_LIMITS, find_secret, path_valid
from agent_runner.orgs.book import OrgBook
from agent_runner.orgs.db import session as store_session
from agent_runner.sync.http import HubRefusal

GITHUB_SIGNS = "github"
"""The signing choice of a commit of a company account's GitHub App: GitHub signs it (ADR-681 section 4)."""
MAX_CHANGES = COMMIT_LIMITS["files"]
MAX_FILE = COMMIT_LIMITS["file_bytes"]
MAX_TOTAL = COMMIT_LIMITS["total_bytes"]
SNAPSHOT_MISSING = "The workspace snapshot of the commit is missing."
UNAVAILABLE = "A GitHub identity of the commit is not connected on this device."
NOT_INSTRUCTING = "A co-author must be a human who instructed this task."
NO_COAUTHOR = (
    "A co-author has no own GitHub identity that can be named. Next step: commit without that co-author, or that"
    " person connects an own GitHub account first."
)
NO_KEY = "The committer identity holds no signing key."
COMPANY_SAME = "A commit of a company account has that account as author and committer."
COMPANY_SIGNED = "A commit of a company account is signed with the key of that account."
COMPANY_NO_KEY = (
    "The company account holds no signing key: an admin of the organization connects it again with a signing key."
)
OTHER_SIGNER = "The signing record names another GitHub account than the committer now."
UNSIGNED_POLICY = (
    'Unsigned commits are not allowed in this workgroup: signing "none" needs the workgroup setting unsigned_commits.'
)
USE_SIGNER = (
    " Next step: commit with github_identity {identity} ({login}), which holds a signing key and may write {repo}."
)
KEEP_SIGNED = ' Next step: commit without signing "none": the commits of {login} are signed.'
NO_SIGNER = (
    " Next step: the task owner connects a GitHub account with a signing key (and releases it to this workgroup), or"
    " an admin of the organization connects the organization's GitHub App as its company account and enables it for"
    " this workgroup (GitHub signs the App's commits)."
)
MERGE_PENDING = (
    "A merge of this repository was prepared in this session and is not pushed yet: commit it with merge: true and push"
    " it, or check the repository out again to drop it."
)
MERGE_NOT_PREPARED = "This session has no prepared merge of branch {branch} to commit: {found}. Next step: {step}."
"""`merge_outdated` of a merge commit without a pending preparation (`_not_prepared`); the branch at GitHub was not
read."""
MERGE_MOVED = (
    "The branch is not at the head this merge was prepared with: the merge was prepared with {branch} at {prepared},"
    " but in {source}, where this commit goes, the branch {state} now. Next step: when that is the repository of the"
    " pull request's branch, the branch moved: call github.merge_base again, resolve the conflicts anew and commit with"
    " merge: true. When it is another one, the commit acts with another GitHub account than github.merge_base did: name"
    " the same github_identity in both calls."
)
"""`merge_outdated` of a merge commit whose branch is not at the preparation's head where the commit goes (`on_base`):
the branch moved, or the commit goes to another repository than the prepared branch (a fork)."""
MOVED = (
    "The branch {branch} is at {head} at GitHub, but the workspace directory {directory} stands on {base}: a commit"
    " would be built against a head the workspace does not hold, so nothing was written. Next step: copy your changes"
    " aside, check that head out (github.checkout with ref {head}) and make them there; github.checkout replaces the"
    " directory."
)


INLINE_BYTES = 2 * 1024 * 1024
"""At most this many bytes of text go inline into one commit's `POST /git/trees` (ADR-798); every further file, and
every file that is no UTF-8 text, is posted as a blob of its own."""
LISTING_ENTRIES = gitdata.LISTING_ENTRIES
"""The bound of the entries of a recursive tree listing, beyond which GitHub cuts it (`truncated`): the kept
listing of an own commit (`own_listing`) stays within it, so no commit reads a whole listing where GitHub would answer
a cut one. Its bytes are bounded by the response cache's bound of one entry (`quota.CACHE_ENTRY_BYTES`)."""


@dataclass(frozen=True)
class Plan:
    tree_sha: str
    entries: list[dict[str, Any]]
    """Tree entries of `POST /git/trees`: deletions (`sha` None) first, then added and modified files."""
    files_changed: int


def _in_scope(path: str, scope: Sequence[str] | None) -> bool:
    return scope is None or any(path == item or path.startswith(item + "/") for item in scope)


def _kind(mode: str) -> str:
    return "commit" if mode == gitobj.SUBMODULE_MODE else "blob"


def _ancestors(path: str) -> list[str]:
    parts = path.split("/")
    return ["/".join(parts[:depth]) for depth in range(1, len(parts))]


def file_mode(old: tuple[str, str] | None, found: snapshot.SnapFile, *, kept: bool) -> str:
    """The mode of a snapshot file in the new tree (module docstring, step 3): its workspace mode for a new file and,
    where the directory holds git's modes (`kept`), for an existing one; else the parent's mode of an existing regular
    file, and `100644`."""
    existing = old is not None and old[0] in gitobj.REGULAR_MODES
    if found.mode is not None and (kept or not existing):
        return found.mode
    return old[0] if old is not None and existing else gitobj.FILE_MODE


def new_tree(
    base: Mapping[str, tuple[str, str]],
    snap: snapshot.Snapshot,
    scope: Sequence[str] | None,
    *,
    kept: bool = False,
) -> dict[str, tuple[str, str]]:
    """The leaf entries of the new tree: `base` changed by the snapshot (module docstring, step 3); `kept`: the
    directory holds git's modes. Linear in the number of files (each path is compared with its ancestors only)."""
    left_out = artefacts.untracked(snap.files, base)
    files = {path: found for path, found in snap.files.items() if not tarsafe.protected(path) and path not in left_out}
    present = set(files)
    skipped = {item["path"] for item in snap.skipped}
    new: dict[str, tuple[str, str]] = {}
    for path, entry in base.items():
        lineage = [path, *_ancestors(path)]
        stays = tarsafe.protected(path) or any(item in skipped for item in lineage)
        if entry[0] in gitobj.REGULAR_MODES and _in_scope(path, scope) and path not in present and not stays:
            continue  # deleted in the workspace
        if any(item in present for item in lineage[1:]):
            continue  # below a path that is a file now
        new[path] = entry
    for path in present:
        for ancestor in _ancestors(path):
            new.pop(ancestor, None)
    for path, found in files.items():
        new[path] = (file_mode(base.get(path), found, kept=kept), found.blob)
    return new


def finish(
    base: Mapping[str, tuple[str, str]],
    new: Mapping[str, tuple[str, str]],
    sizes: Mapping[str, int],
    counted: frozenset[str] | None = None,
    *,
    fmt: str = gitobj.SHA1,
    empty: frozenset[str] | None = None,
) -> Plan:
    """The entries of `new` against `base` and the checks of step 4 (paths, limits). `counted` (a merge commit) names
    the changed paths with new content, the only ones the limits count; `sizes` holds their sizes; `fmt` is the
    repository's object format (`gitobj`), the format of the new tree's SHA.
    `empty` names the empty directories of the new tree (None: those of `base`), which no workspace shows."""
    deleted = sorted(path for path in base if path not in new)
    changed = sorted(path for path, entry in new.items() if base.get(path) != entry)
    if any(not path_valid(path) for path in changed):
        raise CheckFailed("path_invalid", message="A changed file has a path that cannot be committed.")
    limited = changed if counted is None else [path for path in changed if path in counted]
    if (len(deleted) + len(changed) if counted is None else len(limited)) > MAX_CHANGES:
        raise CheckFailed("size_exceeded", message="The commit changes more than 500 files.")
    measured = [sizes[path] for path in limited]
    if any(size > MAX_FILE for size in measured):
        raise CheckFailed("size_exceeded", message="A changed file is larger than 10 MiB.")
    if sum(measured) > MAX_TOTAL:
        raise CheckFailed("size_exceeded", message="The changed files are larger than 50 MiB together.")
    entries: list[dict[str, Any]] = [
        {"path": path, "mode": base[path][0], "type": _kind(base[path][0]), "sha": None} for path in deleted
    ]
    entries += [
        {"path": path, "mode": new[path][0], "type": _kind(new[path][0]), "sha": new[path][1]} for path in changed
    ]
    empty = gitobj.bare(base) if empty is None else empty
    entries += gitobj.bare_entries(base, new, empty, fmt)
    return Plan(gitobj.build_tree(new, fmt, empty), entries, len(deleted) + len(changed))


def plan(
    base: Mapping[str, tuple[str, str]],
    snap: snapshot.Snapshot,
    scope: Sequence[str] | None,
    *,
    kept: bool = False,
    fmt: str = gitobj.SHA1,
) -> Plan:
    """The new tree and its entries relative to `base` (see the module docstring); `CheckFailed` on a refusal."""
    sizes = {path: found.size for path, found in snap.files.items()}
    return finish(base, new_tree(base, snap, scope, kept=kept), sizes, fmt=fmt)


def scan(scratch: Any, entries: Sequence[Mapping[str, Any]]) -> None:
    """The secret patterns in every added or modified file of the snapshot."""
    for entry in entries:
        if entry["sha"] is None:
            continue
        text = snapshot.read_blob(scratch, entry["sha"]).decode("latin-1")
        found = find_secret(text)
        if found is not None:
            raise CheckFailed("secret_detected", message=f"A secret ({found}) was found in a changed file.")


async def _parent(github: GitHubClient, request: PrecheckRequest, source: str, branch: str) -> tuple[str, bool]:
    """The head of `branch` in `source` (the repository or the identity's fork), else the commit of the session's
    latest checkout of the repository; and whether it is the head."""
    tip = await gitdata.tip(github, source, branch)
    if tip is not None:
        return tip, True
    async with store_session(request.context.pool) as conn:
        found = await checkout.base_sha(conn, request.session.id, str(request.params["repo"]))
    if found is None:
        raise CheckFailed("not_found", message="The branch does not exist and the repository was not checked out.")
    return found, False


async def on_base(
    request: PrecheckRequest,
    repo: str,
    branch: str,
    head: str,
    *,
    source: str,
    prep: merge_prep.Prep | None,
    named: bool,
    log: Callable[[str], None] | None,
) -> None:
    """The branch's `head` at GitHub must be a commit the session's workspace directory stands on (module docstring,
    step 1; `gittree.stands_on`), else `non_fast_forward` before anything is written: the commit would be built against
    a head the workspace does not hold. A checkout of that head by its SHA (the step the refusal names) records it as
    the directory's base on both routes, also for a commit of a fork (GitHub answers it through the repository by its
    SHA). Without a recorded state of the directory the commit goes on, with a log line. A merge commit's
    workspace stands on its preparation's head, which the branch in `source` (the repository or the identity's fork)
    must still be at (`merge_outdated` else, `MERGE_MOVED`); the parent of a branch that does not exist yet (`named`
    false) is the checkout's commit itself."""
    if prep is not None:
        if not named or head != prep.head_sha:
            state = f"is at {head}" if named else "does not exist"
            message = MERGE_MOVED.format(branch=branch, prepared=prep.head_sha, source=source, state=state)
            raise CheckFailed("merge_outdated", message=message)
        return
    if not named:
        return
    directory = checkout.directory(repo)
    async with store_session(request.context.pool) as conn:
        found = await gittree.stands_on(conn, request.session.id, directory)
    if not found:
        if log is not None:
            log(f"runner.github commit_base_unknown operation_id={request.operation.id} head={head}")
        return
    if head not in found:
        raise CheckFailed(
            "non_fast_forward", message=MOVED.format(branch=branch, head=head, directory=directory, base=found[-1])
        )


async def _parent_files(
    github: GitHubClient, repo: str, parent: str, fmt: str | None = None
) -> tuple[str, dict[str, tuple[str, str]]]:
    """The parent's tree and its leaf entries, from one listing of the commit's tree (`merge_base.commit_listing`).
    `fmt` is the repository's object format (the branch head's); a commit, tree or entry ID of another format is an
    invalid answer (`upstream_error`). The tree is the one the listed entries make, every subtree as listed
    (`merge_base.listing_tree`): a commit without a changed file keeps that tree, so an answer that names another one is
    invalid as well, and so is a listing without a boolean `truncated` (`merge_base.listed_entries`). The walks of the
    whole listing (`gitobj.flatten`, `gitobj.listing_root`) run in the `bulkio` pool, never in the event loop's
    thread."""
    if fmt is None:
        fmt = gitobj.object_format(parent)
    elif gitobj.object_format(parent) != fmt:
        raise ops.invalid()
    named, listing = await merge_base.commit_listing(github, repo, parent, fmt)
    items = merge_base.listed_entries(listing)
    if items is None:
        raise CheckFailed("size_exceeded", message="The parent tree is too large to compare.")
    try:
        files = await bulkio.run(gitobj.flatten, items, fmt)
    except ValueError:
        raise ops.invalid() from None
    return await merge_base.listing_tree(named, items, parent, fmt), files


async def _merged_bare(
    github: GitHubClient, repo: str, prep: Any, ours: gitobj.Files, theirs: gitobj.Files, *, fmt: str
) -> frozenset[str]:
    """The empty directories of a merge commit (`gitobj.merged_bare`), which its preparation does not name; the files of
    the merge base are read only when the two sides differ in them."""
    if gitobj.bare(ours) == gitobj.bare(theirs):
        return gitobj.bare(ours)
    origin = (await _parent_files(github, repo, prep.merge_base_sha, fmt))[1]
    return gitobj.merged_bare(origin, ours, theirs)


def _git_place(item: Mapping[str, Any]) -> tuple[bytes, ...]:
    """The place of an entry in a recursive listing: every tree before its entries, siblings in git's order, where a
    tree sorts as `<name>/` (`gitobj`)."""
    parts = str(item["path"]).split("/")
    last = parts[-1] + ("/" if item["type"] == "tree" else "")
    return tuple(part.encode("utf-8") for part in [*(part + "/" for part in parts[:-1]), last])


def _applied(items: list[Any], entries: Sequence[Mapping[str, Any]], fmt: str) -> gitobj.Leaves | None:
    """The leaf entries of a listing with a commit's entries applied (a deletion has no `sha`); None when the listing
    is not in git's form (`gitobj.flatten`)."""
    try:
        files = gitobj.flatten(items, fmt)
    except ValueError:
        return None
    for entry in entries:
        path, sha = str(entry["path"]), entry["sha"]
        if entry.get("type") == "tree":  # an empty directory (`gitobj.bare_entries`)
            files.bare = files.bare - {path} if sha is None else files.bare | {path}
        elif sha is None:
            files.pop(path, None)
        else:
            files[path] = (str(entry["mode"]), str(sha))
    return files


def own_listing(
    parent: bytes, *, commit: str, tree_sha: str, entries: Sequence[Mapping[str, Any]], fmt: str
) -> bytes | None:
    """The recursive listing of an own `commit`'s tree as `gitdata.kept` gives it, from the kept listing `parent` of its
    parent with the commit's `entries` applied, so the next commit on it asks GitHub for no tree (`_parent_files`,
    `_keep_listing`). None - the next commit asks as for any other one - when `parent` is no whole listing, the entries
    make another tree than `tree_sha`, or the listing would pass GitHub's bound (`LISTING_ENTRIES`). The checks of the
    parsed listing come before the walk of the whole repository; call it in the `bulkio` pool."""
    try:
        parsed = json.loads(parent)
    except (ValueError, RecursionError):
        return None
    listing = parsed if isinstance(parsed, dict) else {}
    items = listing.get("tree")
    if listing.get("truncated") is not False or not isinstance(items, list) or len(items) > LISTING_ENTRIES:
        return None
    files = _applied(items, entries, fmt)
    try:
        subtrees = {} if files is None else gitobj.trees(files, fmt, files.bare)
    except ValueError:
        return None
    if files is None or subtrees[""] != tree_sha or len(files) + len(subtrees) - 1 > LISTING_ENTRIES:
        return None
    named = {**{path: (gitobj.TREE_MODE, sha) for path, sha in subtrees.items() if path}, **files}
    tree = [
        {
            "path": path,
            "mode": gitobj.LISTED_TREE_MODE if mode == gitobj.TREE_MODE else mode,
            "type": gitobj.listed_type(mode),
            "sha": sha,
        }
        for path, (mode, sha) in named.items()
    ]
    return gitdata.listing_body(commit, sorted(tree, key=_git_place))


async def _keep_listing(github: GitHubClient, repo: str, data: Mapping[str, Any], commit: str) -> None:
    """Keep the listing of the new commit's tree (`own_listing`, in the `bulkio` pool: a whole repository's listing is
    never parsed or built in the event loop's thread) where `merge_base.commit_listing` looks first, from the parent's
    listing this client keeps already: no request of its own."""
    parent, tree_sha = str(data["parent_sha"]), str(data["tree_sha"])
    found = await gitdata.kept(github, repo, parent)
    if found is None:
        return
    entries, fmt = data.get("entries", []), gitobj.object_format(parent)
    raw = await bulkio.run(own_listing, found, commit=commit, tree_sha=tree_sha, entries=entries, fmt=fmt)
    if raw is not None:
        await gitdata.keep_listing(github, repo, commit, raw)


async def keep_made(github: GitHubClient, repo: str, commit: str, answer: object) -> None:
    """Keep GitHub's `answer` to the creation of `commit` as its answer of the Git commit, the same object: the push of
    the commit takes the parents and the verification from it (`push._made`, ADR-370 addendum of 2026-12-26)."""
    await github.keep(objects.commit_path(repo, commit), {}, json.dumps(answer).encode())


async def _modes_kept(request: PrecheckRequest, repo: str) -> bool:
    async with store_session(request.context.pool) as conn:
        return await checkout.modes_kept(conn, request.session.id, repo)


async def _snapshot(request: PrecheckRequest, repo: str, scratch: Any, fmt: str) -> snapshot.Snapshot:
    paths = request.params.get("paths")
    try:
        guest = await snapshot.guest_for(snapshot.env_of(request.context), request.session)
    except snapshot.NoGuest:
        raise CheckFailed("not_found", message="The session has no VM on this device.") from None
    try:
        async with guest:
            return await snapshot.take(guest, request.session.id, checkout.directory(repo), paths, scratch, fmt=fmt)
    except GuestError as error:
        code, _ = snapshot.guest_code(error)
        raise CheckFailed(code, message="The workspace export failed.") from None
    except snapshot.TooLarge:
        raise CheckFailed("size_exceeded", message="The workspace export is too large.") from None
    except snapshot.SnapshotInvalid:
        raise CheckFailed("upstream_error", message="The workspace export was not valid.") from None


def _unavailable(message: str = UNAVAILABLE) -> CheckFailed:
    return CheckFailed("identity_unavailable", message=message)


async def _person(
    request: PrecheckRequest, book: OrgBook, identity_id: object, resolved: identity.Resolved
) -> dict[str, Any]:
    """`{name, email, signing, data, account, operator}` of the identity `identity_id` (None: the acting identity);
    `operator`: the record is used as the operator's account of E-06 - the task owner (`acting.identity_user`) may use
    it only as `operator` (`identity.usable`) and it holds the operator's token (`source:"operator"`, ADR-053)."""
    data, version, source = resolved.data(), resolved.version, resolved.source
    if identity_id is not None:
        try:
            found = await identities.meta(request.context, str(identity_id))
        except HubRefusal as refusal:
            raise (identity.forbidden() if refusal.status == 403 else _unavailable()) from None
        except RecordRefused as refused:
            raise (identity.revoked(str(identity_id), refused) or _unavailable()) from None
        if found is None:
            raise _unavailable()
        user = resolved.acting_user  # the task owner (ADR-628)
        if found.owner_kind == identities.USER and found.owner != user:
            raise identity.foreign(request.context, request.operation, "commit")
        usable = await identity.usable_in(request.context, book, found, user=user, session=request.session)
        if usable is None:
            raise identity.forbidden()
        await identity.refuse_revoked(request.context, found)
        source = usable
        data = {
            **data,
            "github_identity": found.id,
            "identity_owner": found.owner,
            "identity_kind": found.owner_kind,
            "identity_primary": False,
        }
        version = found.version
    try:
        async with ops.identity_body(request.context, request.operation, data) as body:
            named, key = people.login_of(body), isinstance(body.get("signing_key"), dict)
            operator_token = body.get("source") == "operator"
            company_app = identity.company_app(body, str(data["identity_kind"]))
            acts = identity.valid_body(body, str(data["identity_kind"]))  # a person's token as company account: no
    except ops.NotConnected:
        raise _unavailable() from None
    if named is None or not acts:
        raise _unavailable()
    # the account behind the token (the acting identity was checked by the resolution, remembered per version)
    await identity.check_account(request.context, request.operation, data, version)
    return {
        "name": named[1],
        "email": signing.noreply(*named),
        "signing": key or company_app,  # GitHub signs the commits of an App (ADR-681 section 4)
        "data": data,
        "account": named[0],
        "operator": source == identity.OPERATOR and operator_token,
        "app": company_app,
    }


def _is_company(person: Mapping[str, Any]) -> bool:
    """A company record (ADR-113): owned by an organization and not the operator's account used as the E-06 fallback
    of ADR-053, which commits as before (the person has no own account to name). Any other record of the operator's
    organization - one without the operator's token, or one the task may use as its own organization's - stays a
    company account."""
    return bool(person["data"]["identity_kind"] == identities.ORG and not person.get("operator"))


def _company(author: Mapping[str, Any], committer: Mapping[str, Any], choice: object) -> bool:
    """Whether the commit is one of a company account (ADR-113 section 3), checked: author and committer are the same
    company record and the commit is not left unsigned; `CheckFailed` otherwise. That a key of the account signs is
    checked once the signer is known (`commit_identity`). The operator's account is no company account here."""
    if not (_is_company(author) or _is_company(committer)):
        return False
    if author["data"]["github_identity"] != committer["data"]["github_identity"]:
        raise CheckFailed("identity_forbidden", message=COMPANY_SAME)
    if choice == "none":
        raise CheckFailed("identity_forbidden", message=COMPANY_SIGNED)
    return True


async def _keyed(request: PrecheckRequest, data: Mapping[str, Any], account: int, version: int) -> bool:
    """The record of `data` opens, names GitHub account `account`, holds a signing key, and its token is that
    account's at GitHub (`identity.check_account`, as for the committer itself)."""
    try:
        async with ops.identity_body(request.context, request.operation, data) as body:
            named = people.login_of(body)
            if named is None or named[0] != account or not isinstance(body.get("signing_key"), dict):
                return False
            if not identity.valid_body(body, str(data["identity_kind"])):  # a person's token as company account
                return False  # (ADR-681 section 7) lends no key: only the operator's account of an organization does
        await identity.check_account(request.context, request.operation, data, version)
    except (ops.NotConnected, CheckFailed):
        return False
    return True


async def account_signer(
    request: PrecheckRequest, book: OrgBook, resolved: identity.Resolved, account: int
) -> dict[str, Any] | None:
    """Another record of the same GitHub account that the task owner may use and that holds a signing key (FIX-02):
    the owner's primary record, then the records of the owner, the task organization and the operator
    organization - the cached ones first (listed at the hub when none of an owner is cached), and only when none of
    them holds a key the owners' lists read again at the hub (a key added since the last listing). Its key is
    registered at that account, so GitHub verifies the commit as that account's. None when there is none."""
    context, user, org = request.context, resolved.acting_user, request.session.org_id
    own = await identity.primary(context, request.operation)
    if own is not None and await _keyed(request, own.data(), account, own.version):
        return own.data()
    companies = dict.fromkeys(owner for owner in (org, identity.operator_org(context)) if owner is not None)
    owners = [user]
    # owners whose records the user may use: never a company in a private organization (ADR-113); a record of the
    # same account as the committer signs here, so the owner, not the record's workgroup enablement, is checked
    owners += [
        owner
        for owner in companies
        if identity.usable(context, book, owner, identities.ORG, user=user, org_id=org, enabled=True) is not None
    ]

    async def cached_signer() -> dict[str, Any] | None:
        async with store_session(context.pool) as conn:
            records = [found for owner in owners for found in await identities.cached_of(conn, owner)]
        for found in records:  # every record of an owner the user may use (`identity.usable`)
            data = {
                **resolved.data(),
                "github_identity": found.id,
                "identity_owner": found.owner,
                "identity_kind": found.owner_kind,
                "identity_primary": False,
            }
            if await _keyed(request, data, account, found.version):
                return data
        return None

    for owner in owners:
        await identities.known(context, owner)  # a failing list is logged; the cached records are still looked at
    signer = await cached_signer()
    if signer is None:
        for owner in owners:
            await identities.sync_owner(context, owner)
        signer = await cached_signer()
    return signer


def _turn_person(request: PrecheckRequest) -> str | None:
    """The person a company commit names first: the person of the turn (`operation.actor_id`), who instructed the task
    as well - named, never asked for access. The writer of a typed turn is only the person attached when the journal
    arrived (ADR-636 point 5, a guess for the audit), so a trailer that GitHub shows for good never names that person on
    its own; a typed turn and a turn without one known person name the task owner instead, whose agent the session is
    (`acting.identity_user`), so a commit typed into the window still carries a
    human trailer (ADR-113 section 5). Whether the turn was typed is stamped with the operation at its receipt
    (`actor_typed`), so a held operation checked again in a later turn keeps it."""
    person = request.operation.actor_id
    if person is None or getattr(request.operation, "actor_typed", False):
        owner = acting.identity_user(request.operation)
        return None if owner is None else str(owner)
    return str(person)


async def _co_authors(request: PrecheckRequest, committer: Mapping[str, Any], *, company: bool) -> list[dict[str, str]]:
    """The co-author trailers of the commit (module docstring): each named human must have instructed the task and
    have an own primary identity; a company commit names the person of `_turn_person` first, once, when that person
    has one."""
    person = _turn_person(request)
    async with store_session(request.context.pool) as conn:
        humans = [*await acting.instructors(conn, request.session.task_id), *([person] if person else [])]
    named = list(request.params.get("co_authors", []))
    if company and person:  # the person of the turn first, once (ADR-113 section 3)
        named = [person, *(human for human in named if human != person)]
    co_authors = []
    for human in named:
        if human not in humans:
            raise CheckFailed("identity_forbidden", message=NOT_INSTRUCTING)
        found = await people.account(request.context, human)
        if company and human == person:
            # named when the person has an own account apart from the committing one; never a refusal (module
            # docstring): the commit is the company account's either way
            if found is None or found[0] == committer["account"]:
                continue
        elif found is None:
            raise _unavailable(NO_COAUTHOR)
        co_authors.append({"name": found[1], "email": signing.noreply(*found)})
    return co_authors


async def commit_identity(request: PrecheckRequest) -> dict[str, Any]:
    """Author, committer, co-authors and signing of the commit (module docstring); `CheckFailed` otherwise."""
    params, resolved = request.params, identity.current()
    book = await identity.loaded(request.context)
    committer = await _person(request, book, params.get("committer"), resolved)
    author = committer if "author" not in params else await _person(request, book, params["author"], resolved)
    company = _company(author, committer, params.get("signing"))
    co_authors = await _co_authors(request, committer, company=company)
    if committer["app"]:  # ADR-681 section 4: `_company` refused another author and `none`; GitHub signs the commit
        return {
            "author": {"name": committer["name"], "email": committer["email"]},
            "committer": {"name": committer["name"], "email": committer["email"]},
            "co_authors": co_authors,
            "signing": GITHUB_SIGNS,
            "signer": committer["data"],
            "account": committer["account"],
        }
    unsigned = params.get("signing") == "none"
    allowed = unsigned and request.settings.unsigned_commits
    signer: dict[str, Any] | None = committer["data"] if committer["signing"] else None
    if signer is None and not allowed:
        # the committer's own record holds no key: a record of the same account that does signs (FIX-02)
        signer = await account_signer(request, book, resolved, committer["account"])
    if unsigned and not allowed:
        # FIX-03: an unsigned commit needs the request's `none` and the workgroup's permission; the next step is to
        # leave `none` out when the committer's commits are signed, else the identity that signs
        if signer is not None:
            step = KEEP_SIGNED.format(login=committer["name"])
        else:
            step = await _next_step(request, book, committer)
        raise CheckFailed("identity_forbidden", message=UNSIGNED_POLICY + step)
    if unsigned:
        signer = None
    if signer is None and not unsigned:
        # FIX-03: never silently unsigned; a company commit is always signed with a key of that account (ADR-113)
        first = COMPANY_NO_KEY if company else NO_KEY
        raise _unavailable(first + await _next_step(request, book, committer))
    return {
        "author": {"name": author["name"], "email": author["email"]},
        "committer": {"name": committer["name"], "email": committer["email"]},
        "co_authors": co_authors,
        "signing": "none" if signer is None else "key",
        "signer": committer["data"] if signer is None else signer,
        "account": committer["account"],  # the signer's key must belong to it, also at execution (`signing_seed`)
    }


async def _next_step(request: PrecheckRequest, book: OrgBook, committer: Mapping[str, Any]) -> str:
    """The identity to commit with instead (FIX-03): one the task owner (`acting.identity_user`) may act with that holds
    a signing key and may write the repository (`identity.keyed_writer`) - one that writes it itself first, else one
    that writes through its fork (HOT-33, the session names it explicitly) - or what a person can do when there is
    none."""
    repo = str(request.params["repo"])
    context, operation, session = request.context, request.operation, request.session
    skip = str(committer["data"]["github_identity"])
    found = await identity.keyed_writer(context, operation, session, book, repo, skip=skip)
    if found is None:
        found = await identity.keyed_writer(context, operation, session, book, repo, skip=skip, through_fork=True)
    if found is None:
        return NO_SIGNER
    return USE_SIGNER.format(identity=found.found.id, login=found.login, repo=repo)


async def _prepared(request: PrecheckRequest, repo: str, branch: str) -> merge_prep.Prep | None:
    """The preparation a merge commit uses (`merge_outdated` without one); a normal commit while a merge of the
    repository is pending or committed but not pushed is `merge_pending` (ADR-084 section 4)."""
    async with store_session(request.context.pool) as conn:
        found = await merge_prep.latest(conn, request.session.id, repo)
    pending = found is not None and found.state in (merge_prep.PENDING, merge_prep.COMMITTED)
    if request.params.get("merge") is not True:
        if pending:
            raise CheckFailed("merge_pending", message=MERGE_PENDING)
        return None
    if found is None or found.state != merge_prep.PENDING or found.branch != branch:
        raise CheckFailed("merge_outdated", message=_not_prepared(found, branch))
    return found


async def _merge_here(
    request: PrecheckRequest,
    github: GitHubClient,
    repo: str,
    info: dict[str, Any],
    prep: merge_prep.Prep | None,
) -> None:
    """The merge commit of a head in the repository itself is made there: an identity that may only read the repository
    is `identity.WriterNeeded` before a fork is looked for or created (`merge_base.writes_here`), whether the session
    named it or the preparation's own identity may no longer act. A normal commit goes to the repository itself as well
    while the hub names an account that writes it (`branch_home.writes_here`)."""
    if prep is None:
        await branch_home.writes_here(request, github, repo, info, branch=str(request.params["branch"]))
        return
    async with store_session(request.context.pool) as conn:
        here = await merge_prep.in_repository(conn, prep.id)
    if here:
        await merge_base.writes_here(github, repo, info, prep.number)


def _not_prepared(found: merge_prep.Prep | None, branch: str) -> str:
    """Why the session's preparation `found` cannot be committed to `branch`, with the next step
    (`MERGE_NOT_PREPARED`)."""
    step = "call github.merge_base for the pull request in this session, then commit with merge: true"
    if found is None:
        why = (
            "nothing is prepared here (a merge prepared by another session or before the session moved to another"
            " device does not count, and a checkout drops it)"
        )
    elif found.branch != branch:
        why = f"the merge prepared last is of branch {found.branch}"
    else:
        why = f"the merge prepared last is committed already as {found.commit_sha}"
        if found.state == merge_prep.COMMITTED:
            step = "push that commit with github.push"
    return MERGE_NOT_PREPARED.format(branch=branch, found=why, step=step)


async def _marked(
    github: GitHubClient, repo: str, scratch: Any, merged: merge_commit.MergePlan, *, prep: merge_prep.Prep, sides: Any
) -> None:
    bad, suspects = await bulkio.run(merge_commit.marked, scratch, merged, prep)
    merge_commit.refuse_marked(bad)
    if not suspects:
        return
    known: dict[str, frozenset[bytes]] = {}
    await objects.fetch(github, repo, {files[path][1] for path in suspects for files in sides if path in files})
    for path in suspects:
        lines: set[bytes] = set()
        for files in sides:
            if path in files:
                lines |= merge3.marker_lines(await merge_base.blob(github, repo, files[path][1]))
        known[path] = frozenset(lines)
    bad, _ = await bulkio.run(merge_commit.marked, scratch, merged, prep, known)
    merge_commit.refuse_marked(bad)


COAUTHOR_NAMES_AI = (
    "vendor_names={codes}: the co-author trailer of {logins} would name AI. The platform builds that trailer from the"
    " GitHub login of a person who instructed the task, and it writes no name of a vendor or model of AI to GitHub,"
    " also not as part of a login (ADR-657; the rule has no exception list). Next step: commit without that person in"
    " co_authors; in a commit of a company account the platform names the acting person by itself, so commit with"
    " another identity (github_identity) there. The owner decides about such a login."
)


def trailers(message: str, co_authors: Sequence[Mapping[str, str]], *, listed: bool = True) -> None:
    """ADR-657: the message as it will be written, with the co-author trailers the platform adds, names no vendor or
    model of AI - judged before anything is uploaded. The message alone was judged already (`text_gate.vendor_free`),
    so a finding here is a trailer: a person's GitHub login that reads as such a name. The refusal names those logins
    and the cause, and points at what the session can change: `co_authors` when it `listed` them, else the identity
    of a company account's commit, whose acting person the platform names by itself."""
    if not co_authors:
        return
    found = vendor_names.findings(full_message(message, co_authors))
    if found:
        logins = [item["name"] for item in co_authors if vendor_names.findings(full_message("", [item]))]
        codes = sorted({item.code for item in found}, key=vendor_names.CODES.index)
        text = COAUTHOR_NAMES_AI.format(codes=",".join(codes), logins=", ".join(logins))
        raise CheckFailed(
            "params_invalid",
            pointers=["/params/co_authors" if listed else "/params/github_identity"],
            message=text[: vendor_names.LIMIT],
        )


async def check(request: PrecheckRequest) -> PrecheckResult:
    """The pre-check (module docstring). FIX-03: its phases are logged as `github.merge_base` logs its own
    (`merge_base.Progress`: `runner.github commit_phase operation_id= phase=identity|github|export|end
    elapsed_ms=`), so a commit that stays `received` names where it waited."""
    text_gate.vendor_free(request)  # ADR-657: no vendor or model name of AI in the message, before anything is written
    log = merge_base.line_writer(request.context)
    progress = merge_base.Progress(what="commit", operation_id=request.operation.id, log=log)
    try:
        return await _check(request, progress)
    finally:
        progress.phase("end")


async def _check(request: PrecheckRequest, progress: merge_base.Progress) -> PrecheckResult:
    repo, branch = str(request.params["repo"]), str(request.params["branch"])
    context, op_id = request.context, request.operation.id
    attribution = await commit_identity(request)
    progress.phase("identity")
    trailers(str(request.params["message"]), attribution["co_authors"], listed="co_authors" in request.params)
    prep = await _prepared(request, repo, branch)
    async with access.client(request) as github:
        _, routed = await access.writable(
            github, repo, first=lambda info: _merge_here(request, github, repo, info, prep)
        )
        # the branch lives where the commit goes: the fork of an identity that may only read (HOT-33), the
        # repository itself while that fork is still to be created
        source = repo if routed is None or routed["repo"] is None else str(routed["repo"])
        parent, named = await _parent(github, request, source, branch)
        # the repository's object format (SHA-1 or SHA-256) is the one of its commits: blobs and trees are hashed so
        fmt = gitobj.object_format(parent)
        await on_base(request, repo, branch, parent, source=source, prep=prep, named=named, log=progress.log)
        parent_tree, base = await _parent_files(github, source, parent)
        theirs = {} if prep is None else (await _parent_files(github, source, prep.base_sha, fmt))[1]
        # the scratch work (remove, make, trim) and the whole-repository walks run in the `bulkio` pool, never in the
        # event loop's thread (HOT-52 point 6, `shutil.py rmtree <- github/snapshot.py`)
        progress.phase("github")
        await bulkio.run(snapshot.sweep, context)
        scratch = await bulkio.run(snapshot.fresh, context, op_id, request.session.task_id)
        try:
            snap = await _snapshot(request, repo, scratch, fmt)
            progress.phase("export")
            kept = snap.modes and await _modes_kept(request, repo)
            if prep is None:
                found = await bulkio.run(lambda: plan(base, snap, request.params.get("paths"), kept=kept, fmt=fmt))
                upload = [entry["sha"] for entry in found.entries if entry["sha"] is not None]
            else:
                decisions = {item["path"]: item["choice"] for item in request.params.get("decisions", [])}
                empty = await _merged_bare(github, source, prep, base, theirs, fmt=fmt)
                merged = await bulkio.run(
                    lambda: merge_commit.plan(base, theirs, snap, prep, decisions, kept=kept, fmt=fmt, empty=empty)
                )
                await _marked(github, repo, scratch, merged, prep=prep, sides=(base, theirs))
                found = merged.plan
                upload = sorted({merged.new[path][1] for path in merged.upload})
            if found.files_changed == 0 and prep is None and request.params.get("allow_empty") is True:
                found = Plan(parent_tree, [], 0)  # the parent's tree, which its listed entries make (`_parent_files`)
            elif found.files_changed == 0 and prep is None:
                below = " below the listed paths" if request.params.get("paths") else ""
                message = (
                    f"The workspace directory {checkout.directory(repo)} has no changes{below} against the branch."
                )
                raise CheckFailed("no_changes", message=message)
            uploaded = [entry for entry in found.entries if entry["sha"] in upload]
            await bulkio.run(scan, scratch, uploaded)
            await bulkio.run(snapshot.trim, scratch, set(upload))
        except BaseException:
            await bulkio.run(snapshot.remove, context, op_id)
            raise
    tracked = {**theirs, **base}
    data: dict[str, Any] = {
        "parent_sha": parent,
        "parent_tree": parent_tree,
        "tree_sha": found.tree_sha,
        "entries": found.entries,
        "files_changed": found.files_changed,
        "commit": attribution,
        # what the commit holds: the snapshot without the artefacts its parents do not track (`new_tree`), with the
        # execute bits where the directory holds git's modes (HOT-62), as the workspace protection compares
        "workspace_digest": merge_prep.digest(
            ((path, item.blob) for path, item in snap.files.items()),
            tracked,
            {path for path, item in snap.files.items() if item.mode == gitobj.EXEC_MODE} if kept else frozenset(),
        ),
        "workspace_artefacts": list(merge_prep.tracked_artefacts(snap.files, tracked)),
    }
    data |= _routing(github, routed, found.entries)
    if prep is not None:
        data |= {"merge_parent": prep.base_sha, "prep_id": prep.id, "upload": upload}
    # a merge commit never shares the slot of a single-parent commit with the same parent and tree (ADR-084 §4)
    tree_field = found.tree_sha if prep is None else f"{found.tree_sha}+{prep.base_sha}"
    return PrecheckResult(dedupe={"parent_sha": parent, "tree_sha": tree_field}, data=data)


def _routing(
    github: GitHubClient, routed: dict[str, Any] | None, entries: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """The data of where the commit goes (`fork`, HOT-33) and whether the executor's token of a company account's App
    holds `workflows: write` (`workflows`: a tree entry below `.github/workflows/`, module docstring, ADR-681)."""
    found: dict[str, Any] = {} if routed is None else {"fork": routed}
    if github.company_app is not None and app.touches_workflows(str(entry["path"]) for entry in entries):
        found["workflows"] = True
    return found


def inline_text(content: bytes) -> str | None:
    """The text of a file that goes inline into `POST /git/trees` (ADR-798): UTF-8 without a NUL byte, else None
    (the file is posted as a blob)."""
    if b"\0" in content:
        return None
    try:
        return content.decode("utf-8")
    except UnicodeDecodeError:
        return None


async def _blob(github: GitHubClient, repo: str, sha: str, content: bytes) -> None:
    """`POST /git/blobs` of one file; GitHub's SHA must be the local one."""
    blob = {"content": base64.b64encode(content).decode("ascii"), "encoding": "base64"}
    answer = await github.request("POST", f"/repos/{repo}/git/blobs", body=blob)
    if ops.obj(answer.data).get("sha") != sha:
        raise OperationFailed("tree_mismatch", message="GitHub stored a blob with another SHA.")


async def _tree(
    github: GitHubClient, repo: str, base: str, entries: Sequence[Mapping[str, Any]], inline: Mapping[str, str]
) -> object:
    """`POST /git/trees` on `base` with the entries, those whose path `inline` names with their text as `content`
    instead of their SHA; GitHub's tree SHA."""
    tree = [
        {**{name: value for name, value in entry.items() if name != "sha"}, "content": inline[entry["path"]]}
        if entry["path"] in inline
        else dict(entry)
        for entry in entries
    ]
    answer = await github.request("POST", f"/repos/{repo}/git/trees", body={"base_tree": base, "tree": tree})
    return ops.obj(answer.data).get("sha")


async def upload_tree(
    github: GitHubClient,
    repo: str,
    base: str,
    entries: Sequence[Mapping[str, Any]],
    *,
    new: Collection[str],
    read: Callable[[str], Awaitable[bytes]],
    tree_sha: str,
    kinds: Counter[str] | None = None,
) -> bool:
    """`POST /git/trees` on `base` with `entries`, whose blobs named in `new` GitHub does not hold yet (ADR-798 section
    2; `github.rebase` since ADR-809 section 2): every such text (`inline_text`) goes
    inline into the tree, up to `INLINE_BYTES` together and decided per path; every other one is posted as a blob
    first, each content once (`read` gives the bytes of a blob SHA). When GitHub refuses the tree with inline texts (a
    retryable failure aside) or builds another one than `tree_sha`, the texts are posted as blobs and the tree is built
    again from the SHAs. Whether GitHub's tree is `tree_sha` in the end; a write of N texts costs one request.
    `kinds` counts the blobs posted by why: `binary` (no inline text), `large` (beyond the inline room), `fallback`
    (after the tree with inline texts)."""
    tally: Counter[str] = Counter() if kinds is None else kinds
    inline: dict[str, str] = {}
    posted: set[str] = set()
    room = INLINE_BYTES
    for entry in entries:
        sha = entry["sha"]
        if sha is None or sha not in new:
            continue
        content = await read(sha)
        text = inline_text(content)
        if text is not None and len(content) <= room:  # inline in the tree: no request of its own (ADR-798)
            inline[entry["path"]] = text
            room -= len(content)
        elif sha not in posted:
            await _blob(github, repo, sha, content)
            posted.add(sha)
            tally["binary" if text is None else "large"] += 1
    try:
        made = await _tree(github, repo, base, entries, inline)
    except GitHubError as error:
        if not inline or error.retryable:
            raise
        made = None  # GitHub refused the texts inline (too large a body, a text it does not take): as blobs below
    if made != tree_sha and inline:
        # GitHub refused or stored an inline text otherwise than its bytes: the blobs one by one, then the tree again
        for entry in entries:
            if entry["path"] in inline and entry["sha"] not in posted:
                await _blob(github, repo, entry["sha"], inline[entry["path"]].encode("utf-8"))
                posted.add(entry["sha"])
                tally["fallback"] += 1
        made = await _tree(github, repo, base, entries, {})
    return made == tree_sha


def _new(data: Mapping[str, Any]) -> set[str]:
    """The blobs of a commit GitHub does not hold yet: of every added and modified file, of a merge the ones `upload`
    names."""
    upload = data.get("upload")
    leaves = [entry for entry in data.get("entries", []) if entry.get("type") != "tree"]
    named = {entry["sha"] for entry in leaves if entry["sha"] is not None}
    return named if upload is None else named & set(upload)


def _reader(scratch: Any) -> Callable[[str], Awaitable[bytes]]:
    """The reader of the snapshot's files by their SHA."""

    async def read(sha: str) -> bytes:
        try:
            content: bytes = await bulkio.run(snapshot.read_blob, scratch, sha)
        except snapshot.SnapshotInvalid:
            raise OperationFailed("not_found", message=SNAPSHOT_MISSING) from None
        return content

    return read


def _new_trees(items: list[Any], entries: Sequence[Mapping[str, Any]], tree_sha: str) -> list[bytes] | None:
    """The contents of the trees a commit's `entries` make of its parent's listing `items` that the parent does not
    have, the root last; None when they make another tree than `tree_sha`, which GitHub then judges
    (`tree_mismatch`)."""
    fmt = gitobj.object_format(tree_sha)
    files = _applied(items, entries, fmt)
    try:
        made = {} if files is None else gitobj.tree_objects(files, fmt, files.bare)
    except ValueError:
        return None
    if made.get("", ("", b""))[0] != tree_sha:
        return None
    known = {item["sha"] for item in items if item["type"] == "tree"}
    return [content for sha, content in made.values() if sha not in known]


async def _content(
    github: GitHubClient, repo: str, data: Mapping[str, Any], read: Callable[[str], Awaitable[bytes]]
) -> list[tuple[str, bytes]] | None:
    """The objects of a commit GitHub does not hold yet (module docstring, "Executor"): its new blobs and the trees that
    change against the parent's listing; None when that listing cannot be had whole or they are more than one push takes
    (`gitsend.CONTENT_LIMIT`)."""
    parent, tree_sha = str(data["parent_sha"]), str(data["tree_sha"])
    try:
        _named, listing = await merge_base.commit_listing(github, repo, parent, gitobj.object_format(parent))
        items = merge_base.listed_entries(listing)
    except GitHubError:
        return None
    entries: list[dict[str, Any]] = list(data.get("entries", []))
    trees = None if items is None else await bulkio.run(_new_trees, items, entries, tree_sha)
    if trees is None:
        return None
    blobs, size = [], 0
    for sha in sorted(_new(data)):
        blobs.append(("blob", await read(sha)))
        size += len(blobs[-1][1])
        if size > gitsend.CONTENT_LIMIT:  # the way over REST holds one file at a time
            return None
    return [*blobs, *(("tree", content) for content in trees)]


async def _upload(
    github: GitHubClient,
    repo: str,
    data: Mapping[str, Any],
    read: Callable[[str], Awaitable[bytes]],
    *,
    tree_sha: str,
    kinds: Counter[str] | None = None,
) -> None:
    """The new files and the tree of a commit over REST (`upload_tree`); `tree_mismatch` when GitHub's tree differs."""
    entries, base = data["entries"], data["parent_tree"]
    if not await upload_tree(github, repo, base, entries, new=_new(data), read=read, tree_sha=tree_sha, kinds=kinds):
        raise OperationFailed("tree_mismatch", message="GitHub built another tree than the snapshot.")


async def _commit(
    github: GitHubClient, repo: str, data: Mapping[str, Any], scratch: Any, *, body: Mapping[str, Any]
) -> tuple[Any, str, Counter[str], list[tuple[str, bytes]] | None]:
    """`POST /repos/{r}/git/commits` with `body` once GitHub holds the commit's tree (module docstring, "Executor"):
    GitHub's answer, the way the content went (`git`, `rest`, or `none` for a commit that keeps its parent's tree), the
    blobs the way over REST posted, by why, and the objects the commit brought (`_content`). After a push of the content
    a refusal that may mean GitHub does not see the tree sends it over REST and asks once more."""
    path, kinds, read = f"/repos/{repo}/git/commits", Counter[str](), _reader(scratch)
    if not data.get("entries"):
        return (await github.request("POST", path, body=body)).data, "none", kinds, []
    content = await _content(github, repo, data, read)
    if content is not None:
        async with gitsend.held(github, repo, str(body["tree"]), content, body["parents"]) as failed:
            if failed is None:
                try:
                    return (await github.request("POST", path, body=body)).data, "git", kinds, content
                except GitHubError as error:
                    if refused_here(error) or error.kind not in ("unprocessable", "not_found"):
                        raise
    await _upload(github, repo, data, read, tree_sha=str(body["tree"]), kinds=kinds)
    return (await github.request("POST", path, body=body)).data, "rest", kinds, content


async def _create(ctx: OperationContext, github: GitHubClient, scratch: Any) -> dict[str, Any]:
    repo, data = str(ctx.params["repo"]), ctx.data
    routed = data.get("fork")
    forked = (await fork.ensure(github, repo, routed))[0] if isinstance(routed, dict) else None
    repo = forked or repo
    parent, tree_sha = ops.text(data.get("parent_sha"), ops.SHA_RE), ops.text(data.get("tree_sha"), ops.SHA_RE)
    entries: list[dict[str, Any]] = list(data.get("entries", []))
    if not entries and tree_sha != data["parent_tree"]:  # a commit without a changed file keeps the parent's tree
        raise OperationFailed("tree_mismatch", message="GitHub built another tree than the snapshot.")
    merge = data.get("merge_parent")
    parents = [parent] if merge is None else [parent, ops.text(merge, ops.SHA_RE)]
    body = {"message": str(ctx.params["message"]), "tree": tree_sha, "parents": parents}
    body = await _attributed(ctx, github, body, data["commit"])
    answer, way, kinds, content = await _commit(github, repo, data, scratch, body=body)
    commit = ops.text(ops.obj(answer).get("sha"), ops.SHA_RE)
    # how the content went, and why the commit posted blobs of its own (ADR-798): counts only, no path and no content
    ctx.env.log(
        f"runner.github commit_blobs operation_id={ctx.operation.id} way={way} uploads={kinds.total()}"
        f" binary={kinds['binary']} large={kinds['large']} fallback={kinds['fallback']}"
    )
    await _keep_listing(github, repo, data, commit)
    await keep_made(github, repo, commit, answer)
    result = {"commit_sha": commit, "parent_sha": parent, "tree_sha": tree_sha, "files_changed": data["files_changed"]}
    async with store_session(ctx.context.pool) as conn:
        if merge is not None:
            await merge_prep.committed(conn, str(data["prep_id"]), commit)
        digest = data.get("workspace_digest")
        directory = checkout.directory(str(ctx.params["repo"]))
        if isinstance(digest, str):  # the committed snapshot is a known state of the workspace (`merge_base`)
            tracked = tuple(str(path) for path in data.get("workspace_artefacts", []))
            known = merge_prep.Known(digest, commit, str(ctx.params["branch"]), tracked)
            await merge_prep.remember(conn, ctx.session.id, directory, known)
        # the commit's tree, a base for checkpoints once it is pushed (HOT-37), with its execute bits where the
        # directory holds git's modes (ADR-4681 section 8)
        modes = await checkout.modes_kept(conn, ctx.session.id, str(ctx.params["repo"]))
        recorded = await gittree.record_commit(
            conn,
            ctx.session.id,
            directory=directory,
            repo=repo,
            branch=str(ctx.params["branch"]),
            parent=parent,
            commit=commit,
            entries=entries,
            modes=modes,
        )
    if not recorded:
        await _record(
            ctx, github, repo=repo, directory=directory, parent=parent, commit=commit, entries=entries, modes=modes
        )
    if merge is not None:
        result["merge_parent"] = merge
    if forked is not None:
        result["fork"] = forked
    # the session's git data is in the Git mirror before the push (ADR-5951); never a failure of the commit
    return result | await gitmirror_sessions.made(ctx, github, commit, body=body, answer=answer, content=content)


async def _record(
    ctx: OperationContext,
    github: GitHubClient,
    *,
    repo: str,
    directory: str,
    parent: str,
    commit: str,
    entries: Sequence[Mapping[str, Any]],
    modes: bool,
) -> None:
    """The commit's tree when the runner has none of its parent - the parent is the branch head at GitHub (`_parent`),
    which no checkout or commit of this session need have recorded (the head a merge commit's preparation took, a
    directory without a recorded state, `on_base`, or a commit recorded without its tree): the parent's leaf entries,
    read again as the pre-check reads them (`_parent_files`, `gittree.checked_out`), with the commit's entries applied.
    `modes`: the directory holds git's modes, so its execute bits are recorded too (`merge_base.executables`).
    When GitHub does not list them now, the commit is recorded with an unknown tree (`gittree.record_unknown`): a
    checkpoint naming it is uncounted, its reference still names the branch - never are pushed files reported as lost
    (log line `commit_tree_unknown`)."""
    branch = str(ctx.params["branch"])
    executable: frozenset[str] = frozenset()
    try:
        listing = (await _parent_files(github, repo, parent))[1]
        # walks over every path of the repository: never on the event loop
        files: dict[str, str] | None = await bulkio.run(gittree.checked_out, listing)
        executable = await bulkio.run(merge_base.executables, listing)
    except Exception as error:  # the commit exists: no failure of its own, only its tree is not known
        ctx.env.log(f"runner.github commit_tree_unknown operation_id={ctx.operation.id} error={type(error).__name__}")
        files = None
    async with store_session(ctx.context.pool) as conn:
        if files is None:
            await gittree.record_unknown(
                conn, ctx.session.id, directory=directory, repo=repo, branch=branch, commit=commit
            )
        else:
            await gittree.record_commit(
                conn,
                ctx.session.id,
                directory=directory,
                repo=repo,
                branch=branch,
                parent=parent,
                commit=commit,
                entries=entries,
                parent_files=files,
                parent_executable=executable,
                modes=modes,
            )


def full_message(message: str, co_authors: Sequence[Mapping[str, str]]) -> str:
    """The message with one `Co-authored-by` trailer per co-author after a blank line (module docstring)."""
    if not co_authors:
        return message
    lines = "".join(f"Co-authored-by: {item['name']} <{item['email']}>\n" for item in co_authors)
    return message + ("\n" if message.endswith("\n") else "\n\n") + lines


async def signing_seed(ctx: OperationContext, signer: Mapping[str, Any], account: object) -> bytes:
    """The signing seed of the signer record (`identity_unavailable` when it is gone or not valid, or when the record
    opened now names another GitHub account than `account`, the committer's: a newer version of a cached record never
    lends its key to another account); also used by `github.rebase`."""
    try:
        async with ops.identity_body(ctx.context, ctx.operation, signer) as body:
            named = people.login_of(body)
            if named is None or not identity.same_account(named[0], account):
                raise OperationFailed("identity_unavailable", message=OTHER_SIGNER)
            key = body.get("signing_key")
            return b64u_decode(key.get("seed") if isinstance(key, dict) else None, signing.SEED_BYTES)
    except (ops.NotConnected, CryptoError):
        raise OperationFailed("identity_unavailable", message=NO_KEY) from None


async def _attributed(
    ctx: OperationContext, github: GitHubClient, body: dict[str, Any], found: Mapping[str, Any]
) -> dict[str, Any]:
    """`body` with author, committer, the co-author trailers and, with `signing:"key"`, the signature; with
    `signing:"github"` (a company account's App, ADR-681 section 4) only the trailers: no author, committer or
    signature, so GitHub makes the bot both and signs the commit."""
    message = full_message(body["message"], found["co_authors"])
    if found["signing"] == GITHUB_SIGNS:
        return {**body, "message": message}
    when = int(github.wall())
    author = signing.Person(found["author"]["name"], found["author"]["email"], when)
    committer = signing.Person(found["committer"]["name"], found["committer"]["email"], when)
    out = {**body, "message": message, "author": author.api(), "committer": committer.api()}
    if found["signing"] == "key":
        seed = await signing_seed(ctx, found["signer"], found.get("account"))
        text = signing.commit_text(body["tree"], list(body["parents"]), author, committer, message)
        out["signature"] = signing.sign(seed, text)
    return out


async def commit(ctx: OperationContext, github: GitHubClient) -> dict[str, Any]:
    scratch = snapshot.scratch_dir(ctx.context, ctx.operation.id)
    if not await bulkio.run(scratch.is_dir):
        raise OperationFailed("not_found", message=SNAPSHOT_MISSING)
    try:
        result = await _create(ctx, github, scratch)
    except (GitHubError, OperationFailed) as error:
        if not error.retryable:
            await bulkio.run(snapshot.remove, ctx.context, ctx.operation.id)
        raise
    await bulkio.run(snapshot.remove, ctx.context, ctx.operation.id)
    return result


_execute = ops.executor(commit)


async def execute(ctx: OperationContext) -> dict[str, Any]:
    """The executor. It writes git objects (`contents: write`); a commit of a company account's App whose tree entries
    reach below `.github/workflows/` (the pre-check's `workflows`) widens the token by `workflows: write`, which GitHub
    asks for such a tree (ADR-681 section 2, `app.widened`); every other commit asks for no `workflows`."""
    if ctx.data.get("workflows") is not True:
        return await _execute(ctx)
    with app.widened("workflows"):
        return await _execute(ctx)
