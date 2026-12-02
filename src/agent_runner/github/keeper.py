"""The platform keeps open task branches current with their base (HOT-43; daemon task `github_branch_keeper`).

Before this, a task found out that its pull request conflicted only when somebody looked, and every round of
`github.merge_base`, merge commit, push and suite took long enough for the base to move again (#320 on 2026-12-01: five
pull requests landed on `develop` between its push at 11:59 and the next look).

**Which pull requests** (`candidates`): every pull request a task opened on this device (`github.create_pull_request`
succeeded, its own repository, not a fork) whose task still has a live main session - the newest one, which gets the
notice and whose workspace is kept.

**One round** (`run_once`, every `TICK_S`; per candidate under the deliverer's lock of the session, so no prompt is
handed over in between) acts only while that session is `idle` or `suspended` - never during a turn, and never while a
credit or model pause holds it (the notice could not be handed over):

1. the identity: the ADR-078 resolution of an operation of the task (`github.identity.resolve`) whose acting user is
   the person of the session's last turn (`credentials.acting.turn_actor`, as for the continuations of HOT-28);
   none, or no usable identity, is a round without action; the workgroup's repository list and protected branches
   apply (`operations.settings`);
2. a base tip seen before for the pull request (`Seen`, in memory) is checked with one `GET /git/ref` only: unchanged
   means nothing to do. Otherwise `GET /pulls/{n}`: open, not merged, head in the same repository; the base tip from
   its ref and the merge base (`merge_base._tip`, `merge_base._merge_base`); the merge base equal to the tip is up to
   date. A base tip the keeper already acted on for this session and pull request (`runner.branch_keeper`) is not acted
   on again - only its notice is handed over if that failed before, also once the keeper's own merge made the branch
   up to date with it (a conflict or behind notice the branch caught up with by itself is dropped). The notes of
   merges of the keeper on older tips whose notices were never handed over come with the next notice;
3. the merge as `github.merge_base` computes it (`merge3.merge_entries` on the three trees, the line merge of every
   file both sides changed), reading only the contents of those files (`GET /git/blobs`, at most
   `merge_base.MAX_BLOB_READS`);
4. **conflicts**: the row `conflict` with the conflicting paths and the notice naming up to `NAMED_MAX` of them, at
   once;
5. **clean** and the session's workspace equals the branch head (the session is `idle`, no merge of the repository is
   prepared or committed and unpushed, and a fresh export has exactly the head's files - and, where the directory holds
   git's modes (`checkout.modes_kept`, HOT-62), their modes - the workspace protection of
   `github.merge_base`): the keeper merges itself - the new contents as blobs, `POST /git/trees` on the head's tree
   (GitHub's tree must equal the computed one), `POST /git/commits` with the parents `[head, base tip]` and the message
   `MESSAGE`, attributed and signed as every task commit (FIX-03, `Signer`: only now the identity of a write of the
   task's branch is resolved - the one that signs and may write the repository is preferred, as for the task's own
   commits - with `commit.commit_identity` and `commit.attributed`, and the blobs, tree, commit and ref update are
   written with that identity's token; when it cannot be signed or that identity does not open, the keeper does not
   merge and the outcome is `behind`, so the session merges itself and its `github.commit` names the reason), then
   `PATCH /git/refs/heads/<branch> {force: false}` (a branch that moved meanwhile refuses it: the next round tries
   again).
   Then the workspace gets the merged files (one import as `github.merge_base` does, the head's contents from the
   export) and the runner remembers it as clean at the merge commit (`merge_prep.remember`): row and notice `merged`.
   An import that fails is `stale`: the notice asks to check out the branch before the next commit;
6. **clean**, but the workspace holds work that is not on the branch, or the session is suspended: row and notice
   `behind` - the session merges with `github.merge_base` once its work is pushed.

**Migration numbers** (HOT-54, ADR-386 sections 1 and 3, `keeper_migrations`): every round that acts also checks the
branch's own migrations against the new base tip of a base that declares `.agent/migrations.json`. When the keeper
merges itself (step 5) and a new migration of the branch has a number the base took (or that is doubled or leaves a
gap), the branch's new migrations of that series are renumbered from the free number in their order in the merge
commit, and the references to their old names are updated in the branch's own lines; the merge commit message and the
notice say what was renamed. In every other case the notice names each collision with the number to take. A change of
a migration that is on the base, a name that is not `NNNN_<name>.sql` and a name that also names another migration are
only named. A notice handed over in a later round (step 2) names the collisions again from the trees, or the renames
from the merge commit message of a merge the keeper made (it carries the note whenever there is one).

**The notice** (`notify`) is a platform prompt with the sender line `speaker.PLATFORM_BRANCH`, stored with the person of
the session's last turn (`credentials.acting.continuation`, cause `branch`), so a turn that resolves conflicts acts for
that person. A suspended session is resumed for it, as for the continuations of `model.retry`; while a credit or model
pause holds the session it waits for a later round. Its prompt ID is stable per row (`prompt_id`).

**The account's quota** (HOT-52): the keeper is background work. While the GitHub account's `core` budget is below
its reserve (`quota.Budget.low`, 20 %) a round does nothing for the candidate (`skipped reason=quota_low`), so the
steps a person waits for keep the rest; a merge is not written either while the account it is written with (FIX-03:
the one that signs it) is below its reserve - a later round merges. Its requests are counted as `keeper`
(`quota.CALLER`); a base tip it already acted on and told the session about costs one ref read per round, which GitHub
answers with `304` and does not count while the ref is unchanged (`quota.ResponseCache`); the contents of a merge come
from the base's kept archive when more than a few are missing (`merge_base.fill`).

A failing candidate is logged and the others go on; no repository, branch or path is logged (a GitHub refusal names
its kind: `skipped reason=rate_limited` or `github_<kind>`).
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import quote

from psycopg import AsyncConnection

from agent_runner import bulkio
from agent_runner.billing import pause as credit
from agent_runner.credentials import acting
from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.github import (
    checkout,
    commit,
    gitobj,
    heavy,
    identity,
    keeper_migrations,
    merge3,
    merge_base,
    merge_prep,
    ops,
    pull_status,
    pulls,
    quota,
    snapshot,
    tarsafe,
)
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.guestlink.errors import GuestError
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.extensions import CheckFailed, OperationContext, OperationFailed, PrecheckRequest
from agent_runner.operations.rules import branch_valid, protected
from agent_runner.operations.settings import WorkgroupSettings
from agent_runner.prompts import speaker
from agent_runner.prompts.resume import RESUMED, vm_running
from agent_runner.sessions import records
from agent_runner.sessions.env import SessionEnv
from agent_runner.sessions.records import LocalSession
from agent_runner.sync.http import HubTransportError

TICK_S = 120.0
NAMED_MAX = 50
ACTIVE = frozenset({"idle", "suspended"})
STAND_IN_TYPE = "github.push"
"""The operation type of the stand-in operation of the identity resolution: a write to a branch."""
LINE = speaker.check(speaker.PLATFORM_BRANCH)
CAUSE = "branch"
MERGED, STALE, CONFLICT, BEHIND = "merged", "stale", "conflict", "behind"
SEEN_ATTRIBUTE = "github_keeper_seen"
MESSAGE = "Merge {base} into {branch}\n\nKept current by the platform: the base merged without conflicts."
TEXTS = {
    MERGED: (
        "The platform merged the new commits of {base} into the branch {branch} of pull request #{number} ({repo})"
        " without conflicts: merge commit {sha}. Your workspace {dir} holds the merged state; nothing is needed from"
        " you for it. Go on with your instruction if one is open."
    ),
    STALE: (
        "The platform merged the new commits of {base} into the branch {branch} of pull request #{number} ({repo})"
        " without conflicts: merge commit {sha}. Your workspace {dir} could not be updated: check out the branch again"
        " (github.checkout with ref {branch}) before your next commit, or that commit would undo the merge."
    ),
    CONFLICT: (
        "{base} moved and no longer merges into the branch {branch} of pull request #{number} ({repo}) without"
        " conflicts. Conflicting files ({count}): {paths}. If this task still works on the pull request, fix them now:"
        " github.merge_base, resolve, github.commit with merge: true, github.push."
    ),
    BEHIND: (
        "{base} moved; it merges into the branch {branch} of pull request #{number} ({repo}) without conflicts, but"
        " your workspace holds work that is not on the branch, so the platform did not merge. Push your work, then"
        " github.merge_base, github.commit with merge: true and github.push."
    ),
}
CANDIDATES = (
    "SELECT DISTINCT ON (m.id, lower(o.params->>'repo'), (o.result->>'number')::int) m.id::text, o.params->>'repo',"
    " (o.result->>'number')::int FROM runner.operation o JOIN LATERAL (SELECT s.id FROM runner.session s"
    " WHERE s.task_id = o.task_id AND s.depth = 0 AND s.ended_at IS NULL ORDER BY s.created_at DESC, s.id DESC"
    " LIMIT 1) m ON true WHERE o.type = 'github.create_pull_request' AND o.state = 'succeeded'"
    " AND jsonb_typeof(o.result->'number') = 'number' AND NOT o.result ? 'fork'"
    " ORDER BY m.id, lower(o.params->>'repo'), (o.result->>'number')::int, o.created_at DESC"
)
Files = dict[str, tuple[str, str]]


@dataclass(frozen=True)
class Candidate:
    session_id: str
    repo: str
    number: int

    def key(self) -> tuple[str, str, int]:
        return (self.session_id, self.repo.lower(), self.number)


@dataclass(frozen=True)
class Pull:
    """An open pull request of the repository and its base; `merge_base_sha` equal to `base_sha`: up to date."""

    branch: str
    head_sha: str
    base_ref: str
    base_sha: str
    merge_base_sha: str


@dataclass
class Computed:
    a: Files
    b: Files
    result: Files
    conflicts: dict[str, str]
    store: merge_base.Store
    o: Files
    """The merge base's files."""


@dataclass(frozen=True)
class Row:
    outcome: str
    merge_sha: str | None
    conflicts: list[str]
    created_at: datetime
    notified: bool


@dataclass(frozen=True)
class Stand:
    """The stand-in operation of the identity resolution (module docstring, step 1)."""

    actor_id: str
    type: str = STAND_IN_TYPE
    id: str = pull_status.NIL


class Skip(Exception):
    """This round does nothing for the candidate (the reason is logged)."""


def _line(env: Any, text: str) -> None:
    env.log(f"runner.github keeper {text}")


def seen(context: Any) -> dict[tuple[str, str, int], tuple[str, str]]:
    """`Seen`: candidate key -> (base ref, base tip) of the last round that found nothing to do."""
    found: dict[tuple[str, str, int], tuple[str, str]] | None = getattr(context, SEEN_ATTRIBUTE, None)
    if found is None:
        found = {}
        setattr(context, SEEN_ATTRIBUTE, found)
    return found


async def candidates(conn: AsyncConnection[Any]) -> list[Candidate]:
    cur = await conn.execute(CANDIDATES)
    return [Candidate(str(row[0]), str(row[1]), int(row[2])) for row in await cur.fetchall()]


def prompt_id(item: Candidate, base_sha: str, created_at: datetime) -> str:
    """The stable ID of the notice of one row."""
    seed = hashlib.sha256(f"branch:{item.session_id}:{item.repo.lower()}:{item.number}:{base_sha}".encode()).digest()
    return uuid7(int(created_at.timestamp() * 1000), seed[:10])


def notice_text(row: Row, item: Candidate, pull: Pull, migrations: str = "") -> str:
    """The notice of a row, with the paragraph on migration numbers when there is one (module docstring)."""
    text = _outcome_text(row, item, pull)
    return f"{text}\n\n{migrations}" if migrations else text


def _outcome_text(row: Row, item: Candidate, pull: Pull) -> str:
    paths = row.conflicts
    more = f" and {len(paths) - NAMED_MAX} more" if len(paths) > NAMED_MAX else ""
    fields: Mapping[str, object] = {
        "base": pull.base_ref,
        "branch": pull.branch,
        "number": item.number,
        "repo": item.repo,
        "dir": checkout.directory(item.repo),
        "sha": (row.merge_sha or "")[:12],
        "count": len(paths),
        "paths": ", ".join(paths[:NAMED_MAX]) + more,
    }
    return TEXTS[row.outcome].format(**fields)


# -- state of the pull request ---------------------------------------------------------------------------------------


async def read(client: GitHubClient, repo: str, number: int) -> Pull | None:
    """The open pull request of the repository with its base tip and merge base; None when it is closed, merged, from
    another repository or without base or common history."""
    pull = await pulls.read_pull(client, repo, number)
    if pull.get("state") != "open" or pull.get("merged") is True:
        return None
    head, base = ops.obj(pull.get("head")), ops.obj(pull.get("base"))
    head_repo = head.get("repo")
    name = ops.obj(head_repo).get("full_name") if head_repo is not None else None
    if not isinstance(name, str) or name.lower() != repo.lower():
        return None
    ref, base_ref = pulls.ref_of(head), base.get("ref")
    if not branch_valid(base_ref):
        raise ops.invalid()
    try:
        tip = await merge_base._tip(client, repo, str(base_ref))
        common = await merge_base._merge_base(client, repo, tip, ref["sha"])
    except CheckFailed:
        return None
    return Pull(ref["ref"], ref["sha"], str(base_ref), tip, common)


async def compute(context: Any, client: GitHubClient, repo: str, pull: Pull, head: Files, *, scratch: Path) -> Computed:
    """The merge of the base into the head (module docstring, step 3); contents already in `scratch/blobs` (the
    export of the workspace) are not read again, many missing ones come from the base's kept archive (HOT-52)."""
    o = await merge_base.tree_files(client, repo, pull.merge_base_sha)
    b = await merge_base.tree_files(client, repo, pull.base_sha)
    plan = await asyncio.to_thread(merge3.merge_entries, o, head, b)
    store = await bulkio.run(merge_base.Store, scratch / "blobs")
    wanted: set[str] = set()
    for path in plan.content:
        wanted |= {head[path][1], b[path][1]} | ({o[path][1]} if path in o else set())
    try:
        await merge_base.fill(context, client, repo, (pull.base_sha,), wanted=wanted, store=store)
    except merge_base.TooManyBlobs:
        raise Skip("too_many_blobs") from None
    labels = merge3.Labels(pull.branch, pull.base_ref)
    outcome = await asyncio.to_thread(lambda: merge_base.resolve(plan, o, head, b, store=store, labels=labels))
    return Computed(head, b, outcome.result, outcome.conflicts, store, o)


# -- the session's workspace -----------------------------------------------------------------------------------------


async def workspace_is_head(env: SessionEnv, session: LocalSession, repo: str, head: Files, scratch: Path) -> bool:
    """The workspace equals the branch head and nothing is prepared (module docstring, step 5); the export's contents
    stay in `scratch/blobs`."""
    if session.state != "idle":
        return False
    async with env.transaction() as conn:
        prep = await merge_prep.latest(conn, session.id, repo)
    if prep is not None and prep.state in (merge_prep.PENDING, merge_prep.COMMITTED):
        return False
    try:
        guest = await snapshot.guest_for(env, session)
        async with guest, heavy.slot(env.context, "keeper_export", env.log):
            snap = await snapshot.take(guest, session.id, checkout.directory(repo), None, scratch)
    except (snapshot.NoGuest, GuestError, RunnerError, snapshot.TooLarge, snapshot.SnapshotInvalid):
        return False
    if snap.skipped:
        return False
    files = {path: found.blob for path, found in snap.files.items() if not tarsafe.protected(path)}
    if merge_prep.digest(files.items()) != merge_prep.digest(merge_base.workspace_view(head).items()):
        return False
    return not snap.modes or not await _modes_moved(env, session, repo, snap, head)


async def _modes_moved(env: SessionEnv, session: LocalSession, repo: str, snap: snapshot.Snapshot, head: Files) -> bool:
    """Whether a workspace file's mode differs from the head's where the directory holds git's modes (HOT-62)."""
    async with env.transaction() as conn:
        kept = await checkout.modes_kept(conn, session.id, repo)
    modes = {path: found.mode for path, found in snap.files.items() if not tarsafe.protected(path)}
    return kept and bool(merge_base.mode_changes(modes, head))


def _kind(mode: str) -> str:
    return "commit" if mode == gitobj.SUBMODULE_MODE else "blob"


def tree_entries(found: Computed) -> list[dict[str, Any]]:
    """The entries of `POST /git/trees` on the head's tree: deletions first, then added and changed entries."""
    deleted = [
        {"path": path, "mode": entry[0], "type": _kind(entry[0]), "sha": None}
        for path, entry in sorted(found.a.items())
        if path not in found.result
    ]
    changed = [
        {"path": path, "mode": entry[0], "type": _kind(entry[0]), "sha": entry[1]}
        for path, entry in sorted(found.result.items())
        if found.a.get(path) != entry
    ]
    return deleted + changed


@dataclass(frozen=True)
class Signer:
    """What the keeper's merge commit is attributed and signed with (FIX-03): the stand-in operation's pre-check
    request with the pull request's repository. Resolved only when the keeper merges (`attribution`), so a round that
    finds nothing to do costs what it cost before."""

    request: PrecheckRequest
    env: Any

    async def attribution(self) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """The identity of a write of the task's branch (`identity.resolve` of a push to the repository: the one that
        signs and may write it is preferred, as for the task's own commits) - its data, with which the merge commit is
        written - and `commit.commit_identity` for it: author, committer, co-authors and the signer, signed as every
        task commit (never unsigned: the workgroup's permission needs a request that asks for it). None when the commit
        could not be signed (the session merges itself, and its `github.commit` names the reason)."""
        try:
            resolved = await identity.resolve(self.request)
        except (CheckFailed, HubTransportError):
            _line(self.env, f"unsigned_refused session_id={self.request.session.id} code=identity")
            return None
        token = identity.CURRENT.set(resolved)
        try:
            return resolved.data(), await commit.commit_identity(self.request)
        except CheckFailed as refused:
            _line(self.env, f"unsigned_refused session_id={self.request.session.id} code={refused.code}")
            return None
        finally:
            identity.CURRENT.reset(token)

    def context(self) -> OperationContext:
        """The context `commit.attributed` opens the signer record with."""
        request = self.request
        return OperationContext(request.context, request.operation, request.session, {}, {}, 1, self.env)


async def merge_commit(
    client: GitHubClient,
    repo: str,
    pull: Pull,
    found: Computed,
    migrations: str = "",
    *,
    signed: tuple[Signer, dict[str, Any]],
) -> str:
    """The merge commit at GitHub and the fast-forward of the branch (module docstring, step 5); its SHA. The note of
    `keeper_migrations` (`migrations`: the renames, or what the branch still has to fix) is added to the message.
    `signed`: the signer and its attribution - the commit carries author, committer and the signature of a task
    commit (FIX-03, `commit.attributed`)."""
    entries = tree_entries(found)
    known = {sha for _, sha in found.a.values()} | {sha for _, sha in found.b.values()}
    for sha in sorted({entry["sha"] for entry in entries if entry["sha"] is not None} - known):
        body = {"content": base64.b64encode(found.store.read(sha)).decode("ascii"), "encoding": "base64"}
        answer = await client.request("POST", f"/repos/{repo}/git/blobs", body=body)
        if ops.obj(answer.data).get("sha") != sha:
            raise Skip("blob_mismatch")
    answer = await client.request("GET", f"/repos/{repo}/git/commits/{pull.head_sha}")
    tree = ops.text(ops.obj(ops.obj(answer.data).get("tree")).get("sha"), ops.SHA_RE)
    expected = gitobj.build_tree(found.result)
    answer = await client.request("POST", f"/repos/{repo}/git/trees", body={"base_tree": tree, "tree": entries})
    if ops.obj(answer.data).get("sha") != expected:
        raise Skip("tree_mismatch")
    message = MESSAGE.format(base=pull.base_ref, branch=pull.branch) + (f"\n\n{migrations}" if migrations else "")
    created = {"message": message, "tree": expected, "parents": [pull.head_sha, pull.base_sha]}
    signer, attribution = signed
    created = await commit.attributed(signer.context(), client, created, attribution)
    answer = await client.request("POST", f"/repos/{repo}/git/commits", body=created)
    sha = ops.text(ops.obj(answer.data).get("sha"), ops.SHA_RE)
    ref = f"/repos/{repo}/git/refs/heads/{quote(pull.branch, safe='/')}"
    await client.request("PATCH", ref, body={"sha": sha, "force": False})
    return sha


async def refresh(env: SessionEnv, session: LocalSession, repo: str, found: Computed, known: merge_prep.Known) -> bool:
    """The merged files into the workspace and the clean state remembered (module docstring, step 5); False when the
    import failed."""
    files = merge_base.workspace_view(found.result)
    packed = found.store.root.parent / "import.tar"
    executable = merge_base.executables(found.result)
    await asyncio.to_thread(merge_base.write_import, packed, files, found.store, executable)
    size = packed.stat().st_size
    try:
        guest = await snapshot.guest_for(env, session)
        async with (
            guest,
            heavy.slot(env.context, "keeper_import", env.log),
            contextlib.aclosing(checkout.chunks(packed)) as stream,
        ):
            await guest.import_files(session.id, checkout.directory(repo), stream, replace=True, size=size)
    except (snapshot.NoGuest, GuestError, RunnerError):
        return False
    async with env.transaction() as conn:
        await merge_prep.end(conn, session.id, repo)
        await merge_prep.remember(conn, session.id, checkout.directory(repo), known)
    return True


async def act(
    env: SessionEnv,
    session: LocalSession,
    item: Candidate,
    *,
    client: GitHubClient,
    pull: Pull,
    scratch: Path,
    signer: Signer,
) -> tuple[str, str | None, list[str], str]:
    """Steps 3 to 6 of the module docstring: `(outcome, merge sha, conflicting paths, migration note)`. A merge the
    keeper could not sign is left to the session (`behind`, FIX-03)."""
    head = await merge_base.tree_files(client, item.repo, pull.head_sha)
    clean = await workspace_is_head(env, session, item.repo, head, scratch)
    found = await compute(env.context, client, item.repo, pull, head, scratch=scratch)
    series = await keeper_migrations.declared(client, item.repo, found.b)
    plan = keeper_migrations.check(series, found.o, head, found.b)
    told = keeper_migrations.note(plan, pull.base_ref, merged=False)
    if found.conflicts:
        return CONFLICT, None, sorted(found.conflicts), told
    signed = await signer.attribution() if clean else None
    if signed is None:
        return BEHIND, None, [], told
    writer, attribution = signed
    wanted = set(merge_base.workspace_view(found.result).values())
    extra = keeper_migrations.base_versions(plan, found.result, found.b)
    try:
        await merge_base.fill(
            env.context, client, item.repo, (pull.base_sha,), wanted=wanted | extra, store=found.store
        )
    except merge_base.TooManyBlobs:
        if not extra:
            return BEHIND, None, [], told
        try:  # without the base versions: a file whose base version is missing keeps its text and is named
            await merge_base.fill(env.context, client, item.repo, (pull.base_sha,), wanted=wanted, store=found.store)
        except merge_base.TooManyBlobs:
            return BEHIND, None, [], told
    done: list[tuple[str, str]] = []
    edited: list[str] = []
    left: list[str] = []
    if plan.renames:
        found.result, edited, done, left = await asyncio.to_thread(
            keeper_migrations.apply, plan, found.result, found.b, found.store
        )
    told = keeper_migrations.note(plan, pull.base_ref, merged=True, edited=edited, done=done, left=left)
    try:
        # written with the identity that signs it (FIX-03): one identity for the task's commits and the keeper's merges
        async with ops.identity_client(env.context, signer.request.operation, writer) as signing_client:
            if signing_client.low():
                raise Skip("quota_low")  # the writing account's reserve is for steps a person waits for (HOT-52)
            sha = await merge_commit(signing_client, item.repo, pull, found, told, signed=(signer, attribution))
    except ops.NotConnected:
        _line(env, f"unsigned_refused session_id={session.id} code=not_connected")
        return BEHIND, None, [], told
    files = merge_base.workspace_view(found.result)
    async with env.transaction() as conn:
        kept = await checkout.modes_kept(conn, session.id, item.repo)
    # the merged execute bits where the directory holds git's modes (HOT-62), as the workspace protection compares
    executable = merge_base.executables(found.result) if kept else frozenset()
    known = merge_prep.Known(merge_prep.digest(files.items(), executable), sha, pull.branch)
    return (MERGED if await refresh(env, session, item.repo, found, known) else STALE), sha, [], told


async def merge_note(client: GitHubClient, repo: str, merge_sha: str) -> str:
    """The migration note the message of the keeper's merge commit `merge_sha` carries; "" without one, and for a
    commit GitHub no longer has (a force push dropped it) - another refusal is left to a later round."""
    try:
        answer = await client.request("GET", f"/repos/{repo}/git/commits/{merge_sha}")
    except GitHubError as exc:
        if exc.kind != "not_found":
            raise
        return ""
    message = ops.obj(answer.data).get("message")
    _, found, rest = (message if isinstance(message, str) else "").partition(f"\n\n{keeper_migrations.HEADING}")
    return f"{keeper_migrations.HEADING}{rest}".strip() if found else ""


async def recall(client: GitHubClient, item: Candidate, pull: Pull, row: Row) -> str:
    """The migration note of a notice handed over in a later round (module docstring): for a row the keeper merged the
    note its merge commit message carries ("" without one), otherwise from the trees."""
    if row.merge_sha is not None:
        return await merge_note(client, item.repo, row.merge_sha)
    o = await merge_base.tree_files(client, item.repo, pull.merge_base_sha)
    head = await merge_base.tree_files(client, item.repo, pull.head_sha)
    base = await merge_base.tree_files(client, item.repo, pull.base_sha)
    series = await keeper_migrations.declared(client, item.repo, base)
    return keeper_migrations.note(keeper_migrations.check(series, o, head, base), pull.base_ref, merged=False)


# -- notice ----------------------------------------------------------------------------------------------------------


async def notify(deliverer: Any, session_id: str, notice_id: str, text: str) -> bool:
    """Hand the notice to the session (module docstring, "The notice"); False when it must wait for a later round."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        session = await records.get(conn, session_id)
    if session is None or session.state not in ACTIVE or credit.deferred(env, session):
        return False
    if session.state == "suspended" and await deliverer.resumer.resume(session) != RESUMED:
        return False
    async with env.transaction() as conn:
        current = await records.get(conn, session_id)
    row = None if current is None else await vm_running(env, current)
    if row is None:
        return False
    async with env.transaction() as conn:
        actor = await acting.turn_actor(conn, session_id)
        await acting.continuation(conn, session_id=session_id, prompt_id=notice_id, actor_id=actor, cause=CAUSE)
    try:
        async with await env.client(row) as guest:
            await speaker.register(
                env, guest, vm_id=row.id, session_id=session_id, prompt_id=notice_id, text=text, line=LINE
            )
    except (GuestError, RunnerError) as exc:
        _line(env, f"notice_failed session_id={session_id} code={exc.code}")
        return False
    return True


# -- rows ------------------------------------------------------------------------------------------------------------

ROW_WHERE = "session_id = %s AND repo = %s AND number = %s AND base_sha = %s"


async def stored(conn: AsyncConnection[Any], item: Candidate, base_sha: str) -> Row | None:
    cur = await conn.execute(
        f"SELECT outcome, merge_sha, conflicts, created_at, notified_at FROM runner.branch_keeper WHERE {ROW_WHERE}",
        (*item.key(), base_sha),
    )
    found = await cur.fetchone()
    if found is None:
        return None
    return Row(str(found[0]), found[1], list(found[2]), found[3], found[4] is not None)


async def record(
    conn: AsyncConnection[Any], item: Candidate, pull: Pull, *, outcome: str, merge_sha: str | None, paths: list[str]
) -> None:
    await conn.execute(
        "INSERT INTO runner.branch_keeper (session_id, repo, number, base_sha, head_sha, outcome, merge_sha, conflicts)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
        (*item.key(), pull.base_sha, pull.head_sha, outcome, merge_sha, json.dumps(paths)),
    )


async def _told(env: SessionEnv, item: Candidate, pull: Pull) -> None:
    async with env.transaction() as conn:
        query = f"UPDATE runner.branch_keeper SET notified_at = now() WHERE {ROW_WHERE}"
        await conn.execute(query, (*item.key(), pull.base_sha))


UNTOLD = (
    "SELECT outcome, merge_sha, created_at FROM runner.branch_keeper WHERE session_id = %s AND repo = %s"
    " AND number = %s AND base_sha <> %s AND merge_sha IS NOT NULL AND notified_at IS NULL ORDER BY created_at"
)


async def _hand_over(
    deliverer: Any, client: GitHubClient, item: Candidate, pull: Pull, row: Row, *, migrations: str
) -> None:
    """The notice of `row`; the notes of earlier merges of the keeper on older base tips whose notices were never
    handed over come first (of a merge that could not update the workspace with its notice, which asks to check out
    the branch again), so a renumbering is told also when the base moved again in between."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        cur = await conn.execute(UNTOLD, (*item.key(), pull.base_sha))
        earlier = [Row(str(outcome), str(sha), [], created, False) for outcome, sha, created in await cur.fetchall()]
    notes: list[str] = []
    for old in earlier:
        notes += [_outcome_text(old, item, pull)] if old.outcome == STALE else []
        notes.append(await merge_note(client, item.repo, str(old.merge_sha)))
    untold = [str(old.merge_sha) for old in earlier]
    text = "\n\n".join(note for note in (*notes, migrations) if note)
    notice = prompt_id(item, pull.base_sha, row.created_at)
    if await notify(deliverer, item.session_id, notice, notice_text(row, item, pull, text)):
        await _told(env, item, pull)
        if untold:
            async with env.transaction() as conn:
                await conn.execute(
                    "UPDATE runner.branch_keeper SET notified_at = now() WHERE session_id = %s AND repo = %s"
                    " AND number = %s AND merge_sha = ANY(%s) AND notified_at IS NULL",
                    (*item.key(), untold),
                )


# -- the round -------------------------------------------------------------------------------------------------------


async def _client_data(
    env: SessionEnv, session: LocalSession, actor: str, repo: str
) -> tuple[Any, dict[str, Any], WorkgroupSettings, Signer]:
    """The identity of the round (module docstring, step 1) and the `Signer` of a merge commit in `repo` (resolved only
    when the keeper merges, FIX-03)."""
    async with env.transaction() as conn:
        settings = await workgroup_settings.load(conn, env.storage_key, session.wg_id)
    operation = cast(Any, Stand(actor))
    try:
        found = await identity.resolve(PrecheckRequest(env.context, operation, session, settings, {}))
    except (CheckFailed, HubTransportError):
        raise Skip("identity") from None
    if found is None:
        raise Skip("identity")
    signer = Signer(PrecheckRequest(env.context, operation, session, settings, {"repo": repo}), env)
    return operation, found.data(), settings, signer


async def keep(deliverer: Any, item: Candidate) -> str | None:
    """One candidate (module docstring, "One round"); the outcome acted on, None for nothing new."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        session = await records.get(conn, item.session_id)
        actor = None if session is None else await acting.turn_actor(conn, item.session_id)
    if session is None or session.state not in ACTIVE:
        return None
    if actor is None:
        raise Skip("no_actor")
    operation, data, settings, signer = await _client_data(env, session, actor, item.repo)
    if not settings.allows(item.repo):
        raise Skip("repo_not_allowed")
    caller = quota.CALLER.set(("keeper", item.session_id))
    try:
        async with ops.identity_client(env.context, operation, data) as client:
            return await _keep(deliverer, session, item, client, settings, signer=signer)
    except ops.NotConnected:
        raise Skip("not_connected") from None
    finally:
        quota.CALLER.reset(caller)


async def _unchanged(client: GitHubClient, item: Candidate, known: tuple[str, str] | None) -> bool:
    if known is None:
        return False
    try:
        return await merge_base._tip(client, item.repo, known[0]) == known[1]
    except CheckFailed:
        return False


async def _keep(
    deliverer: Any,
    session: LocalSession,
    item: Candidate,
    client: GitHubClient,
    settings: WorkgroupSettings,
    *,
    signer: Signer,
) -> str | None:
    env: SessionEnv = deliverer.env
    if client.low():
        raise Skip("quota_low")  # steps a person waits for keep the rest of the account's quota (HOT-52)
    memory = seen(env.context)
    if await _unchanged(client, item, memory.get(item.key())):
        return None
    pull = await read(client, item.repo, item.number)
    if pull is None or protected(pull.branch, settings.protected_branches):
        memory.pop(item.key(), None)
        return None
    async with env.transaction() as conn:
        row = await stored(conn, item, pull.base_sha)
    if row is not None and not row.notified and row.merge_sha is None and pull.merge_base_sha == pull.base_sha:
        # a conflict or behind notice the branch caught up with by itself meanwhile: nothing to tell any more
        await _told(env, item, pull)
    elif row is not None and not row.notified:
        # also after the keeper's own merge, when the branch is up to date with this tip; a session a credit or model
        # pause holds takes no notice, so its note is not read for nothing (HOT-52)
        if not credit.deferred(env, session):
            await _hand_over(deliverer, client, item, pull, row, migrations=await recall(client, item, pull, row))
        return None
    if row is not None or pull.merge_base_sha == pull.base_sha:
        # up to date, or acted on and told: nothing to do until the base moves again - one ref read per round (HOT-52)
        memory[item.key()] = (pull.base_ref, pull.base_sha)
        return None
    if credit.deferred(env, session):
        return None  # never merged over a session that cannot be told: the first round after the pause acts
    name = f"keeper-{item.session_id}-{item.number}"
    scratch = await bulkio.run(snapshot.fresh, env.context, name)
    try:
        outcome, sha, paths, migrations = await act(
            env, session, item, client=client, pull=pull, scratch=scratch, signer=signer
        )
    finally:
        await bulkio.run(snapshot.remove, env.context, name)
    async with env.transaction() as conn:
        await record(conn, item, pull, outcome=outcome, merge_sha=sha, paths=paths)
        row = await stored(conn, item, pull.base_sha)
    assert row is not None
    await _hand_over(deliverer, client, item, pull, row, migrations=migrations)
    flag = "yes" if migrations else "no"
    _line(env, f"acted session_id={item.session_id} outcome={outcome} conflicts={len(paths)} migrations={flag}")
    return outcome


async def run_once(deliverer: Any) -> None:
    """One round over every candidate (module docstring)."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        found = await candidates(conn)
    for item in found:
        try:
            async with deliverer.lock(item.session_id):
                await keep(deliverer, item)
        except Skip as skip:
            _line(env, f"skipped session_id={item.session_id} reason={skip}")
        except GitHubError as exc:
            reason = "rate_limited" if exc.kind == "rate_limited" else f"github_{exc.kind}"
            _line(env, f"skipped session_id={item.session_id} reason={reason}")
        except (OperationFailed, RunnerError, GuestError) as exc:
            _line(env, f"failed session_id={item.session_id} error={type(exc).__name__}")
