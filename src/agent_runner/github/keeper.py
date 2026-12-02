"""The platform keeps open task branches current with their base (HOT-43; daemon task `github_branch_keeper`).

Before this, a task found out that its pull request conflicted only when somebody looked, and every round of
`github.merge_base`, merge commit, push and suite took long enough for the base to move again (#320 on 2026-12-01: five
pull requests landed on `develop` between its push at 11:59 and the next look).

**Which pull requests** (`candidates`): every pull request a task opened on this device (`github.create_pull_request`
succeeded, its own repository, not a fork) whose task still has a live main session - the newest one, which gets the
notice and whose workspace is kept.

**One round** (`run_once`, every `TICK_S`) acts only while that session is `idle` or `suspended` - never during a turn.
An instruction of a person always comes first (review of HOT-43): GitHub reads, the export and the merge run without
the deliverer's lock of the session; the lock is taken only for the short switch - the ref update, the workspace
import and the notice - and only when nobody waits for it, and the keeper gives way at every safe point to a prompt
that arrived (`Deliverer.wanted`, an open delivery, any prompt since the export: `_marker`); then the round does
nothing for the candidate (`skipped reason=prompt_waiting`) and the next round tries again:

1. the identity: the ADR-078 resolution of an operation of the task (`github.identity.resolve`) whose acting user is
   the person of the session's last turn (`credentials.acting.turn_actor`, as for the continuations of HOT-28);
   none, or no usable identity, is a round without action; the workgroup's repository list and protected branches
   apply (`operations.settings`);
2. a base tip seen before for the pull request (`Seen`, in memory) is checked with one `GET /git/ref` only: unchanged
   means nothing to do. Otherwise `GET /pulls/{n}`: open, not merged, head in the same repository; the base tip from
   its ref and the merge base (`merge_base._tip`, `merge_base._merge_base`); the merge base equal to the tip is up to
   date. A base tip the keeper already acted on for this session and pull request (`runner.branch_keeper`) is not acted
   on again - only its notice is handed over if that failed before;
3. the merge as `github.merge_base` computes it (`merge3.merge_entries` on the three trees, the line merge of every
   file both sides changed), reading only the contents of those files (`GET /git/blobs`, at most
   `merge_base.MAX_BLOB_READS`);
4. **conflicts**: the row `conflict` with the conflicting paths and the notice naming up to `NAMED_MAX` of them, at
   once;
5. **clean** and the session's workspace equals the branch head (the session is `idle`, no merge of the repository is
   prepared or committed and unpushed, and a fresh export has exactly the head's files - the workspace protection of
   `github.merge_base`): the keeper merges itself - the new contents as blobs, `POST /git/trees` on the head's tree
   (GitHub's tree must equal the computed one), `POST /git/commits` with the parents `[head, base tip]`, the message
   `MESSAGE` and the SSH signature of the resolved identity's key over exactly that commit object (`signer_of`,
   `signing.commit_text`, as `github.commit` signs; CONTRIBUTING: commits are signed). In the switch the row is
   written `merging` with the merge commit's SHA first, then `PATCH /git/refs/heads/<branch> {force: false}` (a branch
   that moved meanwhile refuses it: the row goes, the next round tries again), then the workspace gets the merged files
   (one import as `github.merge_base` does, the head's contents from the export) and the runner remembers it as clean
   at the merge commit (`merge_prep.remember`): row and notice `merged`. An import that fails is `stale`: the notice
   asks to check out the branch before the next commit. A `merging` row a stopped daemon left behind is finished by
   the next round (`_open`): the branch at the merge commit is `stale` (the notice asks for a checkout), else the row
   goes;
6. **clean**, but the workspace holds work that is not on the branch, the session is suspended or the identity holds
   no signing key: row and notice `behind` - the session merges with `github.merge_base` once its work is pushed.

**The notice** (`notify`) is a platform prompt with the sender line `speaker.PLATFORM_BRANCH`, stored with the person of
the session's last turn (`credentials.acting.continuation`, cause `branch`), so a turn that resolves conflicts acts for
that person. A suspended session is resumed for it, as for the continuations of `model.retry`; while a credit or model
pause holds the session it waits for a later round. Its prompt ID is stable per row (`prompt_id`).

**The account's quota** (HOT-52): the keeper is background work. While the GitHub account's `core` budget is below
its reserve (`quota.Budget.low`, 20 %) a round does nothing for the candidate (`skipped reason=quota_low`), so the
steps a person waits for keep the rest; while operations of the pipeline wait for GitHub (its quota, or GitHub that did
not answer) it does nothing either (`skipped reason=github_waiting`), so after a reset those steps ask first. Its
requests are counted as `keeper` (`quota.CALLER`); a base tip it already
acted on and told the session about costs one ref read per round, which GitHub answers with `304` and does not count
while the ref is unchanged (`quota.ResponseCache`); the contents of a merge come from the base's kept archive when more
than a few are missing (`merge_base.fill`).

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
from agent_runner.crypto.encoding import b64u_decode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.errors import RunnerError
from agent_runner.github import (
    checkout,
    gitobj,
    identity,
    merge3,
    merge_base,
    merge_prep,
    ops,
    people,
    pull_status,
    pulls,
    quota,
    signing,
    snapshot,
    tarsafe,
)
from agent_runner.github.client import GitHubClient, GitHubError
from agent_runner.guestlink.errors import GuestError
from agent_runner.operations import settings as workgroup_settings
from agent_runner.operations.extensions import CheckFailed, OperationFailed, PrecheckRequest
from agent_runner.operations.rules import branch_valid, protected
from agent_runner.operations.settings import WorkgroupSettings
from agent_runner.prompts import queue, speaker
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
MERGED, STALE, CONFLICT, BEHIND, MERGING = "merged", "stale", "conflict", "behind", "merging"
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


def notice_text(row: Row, item: Candidate, pull: Pull) -> str:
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
    return Computed(head, b, outcome.result, outcome.conflicts, store)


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
        async with guest:
            snap = await snapshot.take(guest, session.id, checkout.directory(repo), None, scratch)
    except (snapshot.NoGuest, GuestError, RunnerError, snapshot.TooLarge, snapshot.SnapshotInvalid):
        return False
    if snap.skipped:
        return False
    files = {path: found.blob for path, found in snap.files.items() if not tarsafe.protected(path)}
    view = merge_base.workspace_view(head)
    return merge_prep.digest(files.items(), view) == merge_prep.digest(view.items(), view)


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
    """The resolved identity as author and committer of the keeper's merge commit, with its signing seed."""

    name: str
    email: str
    seed: bytes


async def signer_of(env: SessionEnv, operation: Any, data: Mapping[str, Any]) -> Signer | None:
    """The resolved identity's login, noreply address and signing seed; None when it holds no usable key (the keeper
    then never merges itself: `behind`)."""
    try:
        async with ops.identity_body(env.context, operation, data) as body:
            named, key = people.login_of(body), body.get("signing_key")
            if named is None or not isinstance(key, dict):
                return None
            seed = b64u_decode(key.get("seed"), signing.SEED_BYTES)
    except (ops.NotConnected, CryptoError):
        return None
    return Signer(named[1], signing.noreply(*named), seed)


async def merge_commit(client: GitHubClient, repo: str, pull: Pull, found: Computed, signer: Signer) -> str:
    """The signed merge commit at GitHub (module docstring, step 5); its SHA. The branch does not move here."""
    entries = tree_entries(found)
    known = {sha for _, sha in found.a.values()} | {sha for _, sha in found.b.values()}
    for sha in sorted({entry["sha"] for entry in entries if entry["sha"] is not None} - known):
        content = await bulkio.run(found.store.read, sha)
        body = {"content": base64.b64encode(content).decode("ascii"), "encoding": "base64"}
        answer = await client.request("POST", f"/repos/{repo}/git/blobs", body=body)
        if ops.obj(answer.data).get("sha") != sha:
            raise Skip("blob_mismatch")
    answer = await client.request("GET", f"/repos/{repo}/git/commits/{pull.head_sha}")
    tree = ops.text(ops.obj(ops.obj(answer.data).get("tree")).get("sha"), ops.SHA_RE)
    expected = gitobj.build_tree(found.result)
    answer = await client.request("POST", f"/repos/{repo}/git/trees", body={"base_tree": tree, "tree": entries})
    if ops.obj(answer.data).get("sha") != expected:
        raise Skip("tree_mismatch")
    message = MESSAGE.format(base=pull.base_ref, branch=pull.branch)
    person = signing.Person(signer.name, signer.email, int(client.wall()))
    parents = [pull.head_sha, pull.base_sha]
    text = signing.commit_text(expected, parents, person, person, message)
    created = {
        "message": message,
        "tree": expected,
        "parents": parents,
        "author": person.api(),
        "committer": person.api(),
        "signature": signing.sign(signer.seed, text),
    }
    answer = await client.request("POST", f"/repos/{repo}/git/commits", body=created)
    return ops.text(ops.obj(answer.data).get("sha"), ops.SHA_RE)


async def refresh(env: SessionEnv, session: LocalSession, repo: str, found: Computed, known: merge_prep.Known) -> bool:
    """The merged files into the workspace and the clean state remembered (module docstring, step 5); False when the
    import failed."""
    files = merge_base.workspace_view(found.result)
    packed = found.store.root.parent / "import.tar"
    await bulkio.run(merge_base.write_import, packed, files, found.store)
    size = (await bulkio.run(packed.stat)).st_size
    try:
        guest = await snapshot.guest_for(env, session)
        async with guest, contextlib.aclosing(checkout.chunks(packed)) as stream:
            await guest.import_files(session.id, checkout.directory(repo), stream, replace=True, size=size)
    except (snapshot.NoGuest, GuestError, RunnerError):
        return False
    async with env.transaction() as conn:
        await merge_prep.end(conn, session.id, repo)
        await merge_prep.remember(conn, session.id, checkout.directory(repo), known)
    return True


# -- giving way to instructions ---------------------------------------------------------------------------------------

MARKER = (
    "SELECT (SELECT count(*) FROM runner.prompt_delivery WHERE session_id = %s)"
    " + (SELECT count(*) FROM runner.platform_prompt WHERE session_id = %s)"
)


async def _marker(env: SessionEnv, session_id: str) -> int:
    """Every prompt the session ever got, from a person or the platform: it changes when a turn may have run."""
    async with env.transaction() as conn:
        cur = await conn.execute(MARKER, (session_id, session_id))
        row = await cur.fetchone()
    assert row is not None  # a count always answers one row
    return int(row[0])


async def _interrupted(deliverer: Any, session_id: str, marker: int | None) -> bool:
    """A prompt waits for the session or arrived since `marker` (None: not compared), or the session left `idle`/
    `suspended`: the keeper gives way (module docstring)."""
    env: SessionEnv = deliverer.env
    if session_id in deliverer.wanted:
        return True
    async with env.transaction() as conn:
        session = await records.get(conn, session_id)
        rows = await queue.open_rows(conn, session_id)
    if session is None or session.state not in ACTIVE or rows:
        return True
    return marker is not None and await _marker(env, session_id) != marker


@contextlib.asynccontextmanager
async def _switch(deliverer: Any, session_id: str, marker: int | None) -> Any:
    """The deliverer's lock of the session for the keeper's short switch, only while nobody waits for it and no
    prompt arrived (`_interrupted`); `Skip("prompt_waiting")` otherwise. The keeper never waits for the lock."""
    lock: asyncio.Lock = deliverer.lock(session_id)
    if lock.locked() or await _interrupted(deliverer, session_id, marker):
        raise Skip("prompt_waiting")
    async with lock:
        if await _interrupted(deliverer, session_id, marker):
            raise Skip("prompt_waiting")
        yield


async def act(
    deliverer: Any,
    session: LocalSession,
    item: Candidate,
    *,
    client: GitHubClient,
    pull: Pull,
    scratch: Path,
    signer: Signer | None,
) -> tuple[str, str | None, list[str]]:
    """Steps 3 to 6 of the module docstring: `(outcome, merge sha, conflicting paths)`; a merged or stale outcome has
    its row written already (`_merged`)."""
    env: SessionEnv = deliverer.env
    marker = await _marker(env, session.id)
    head = await merge_base.tree_files(client, item.repo, pull.head_sha)
    clean = await workspace_is_head(env, session, item.repo, head, scratch)
    found = await compute(env.context, client, item.repo, pull, head, scratch=scratch)
    if found.conflicts:
        return CONFLICT, None, sorted(found.conflicts)
    if not clean or signer is None:
        return BEHIND, None, []
    wanted = set(merge_base.workspace_view(found.result).values())
    try:
        await merge_base.fill(env.context, client, item.repo, (pull.base_sha,), wanted=wanted, store=found.store)
    except merge_base.TooManyBlobs:
        return BEHIND, None, []
    sha = await merge_commit(client, item.repo, pull, found, signer)
    outcome = await _merged(deliverer, session, item, client=client, pull=pull, found=found, sha=sha, marker=marker)
    return outcome, sha, []


async def _merged(
    deliverer: Any,
    session: LocalSession,
    item: Candidate,
    *,
    client: GitHubClient,
    pull: Pull,
    found: Computed,
    sha: str,
    marker: int,
) -> str:
    """The switch (module docstring, step 5): row `merging`, the branch moved, the workspace imported, the row
    `merged` or `stale`."""
    env: SessionEnv = deliverer.env
    files = merge_base.workspace_view(found.result)
    async with _switch(deliverer, session.id, marker):
        async with env.transaction() as conn:
            await record(conn, item, pull, outcome=MERGING, merge_sha=sha, paths=[])
        ref = f"/repos/{item.repo}/git/refs/heads/{quote(pull.branch, safe='/')}"
        try:
            await client.request("PATCH", ref, body={"sha": sha, "force": False})
        except GitHubError:
            async with env.transaction() as conn:
                await drop(conn, item, pull.base_sha)
            raise
        known = merge_prep.known_of(files, sha, pull.branch)
        outcome = MERGED if await refresh(env, session, item.repo, found, known) else STALE
        async with env.transaction() as conn:
            await settle(conn, item, pull.base_sha, outcome)
    return outcome


# -- notice ----------------------------------------------------------------------------------------------------------


async def notify(deliverer: Any, session_id: str, notice_id: str, text: str) -> bool:
    """Hand the notice to the session (module docstring, "The notice"); False when it must wait for a later round."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        session = await records.get(conn, session_id)
    if session is None or session.state not in ACTIVE or credit.deferred(env, session):
        return False
    # the resume (a VM start) runs without the session's lock: an instruction never waits for it
    if session.state == "suspended" and await deliverer.resumer.resume(session) != RESUMED:
        return False
    async with env.transaction() as conn:
        current = await records.get(conn, session_id)
    row = None if current is None else await vm_running(env, current)
    if row is None:
        return False
    try:
        async with _switch(deliverer, session_id, None):
            async with env.transaction() as conn:
                actor = await acting.turn_actor(conn, session_id)
                await acting.continuation(conn, session_id=session_id, prompt_id=notice_id, actor_id=actor, cause=CAUSE)
            async with await env.client(row) as guest:
                await speaker.register(
                    env, guest, vm_id=row.id, session_id=session_id, prompt_id=notice_id, text=text, line=LINE
                )
    except Skip:
        return False  # a prompt of a person comes first; the notice follows in a later round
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


async def settle(conn: AsyncConnection[Any], item: Candidate, base_sha: str, outcome: str) -> None:
    """A `merging` row becomes `merged` or `stale`."""
    await conn.execute(
        f"UPDATE runner.branch_keeper SET outcome = %s WHERE {ROW_WHERE} AND outcome = %s",
        (outcome, *item.key(), base_sha, MERGING),
    )


async def drop(conn: AsyncConnection[Any], item: Candidate, base_sha: str) -> None:
    """A `merging` row whose branch did not move: nothing happened, the next round tries again."""
    await conn.execute(
        f"DELETE FROM runner.branch_keeper WHERE {ROW_WHERE} AND outcome = %s", (*item.key(), base_sha, MERGING)
    )


async def opened_merge(conn: AsyncConnection[Any], item: Candidate) -> tuple[str, str] | None:
    """`(base_sha, merge_sha)` of a `merging` row of the candidate (a daemon stopped during the switch)."""
    cur = await conn.execute(
        "SELECT base_sha, merge_sha FROM runner.branch_keeper WHERE session_id = %s AND repo = %s AND number = %s"
        " AND outcome = %s",
        (*item.key(), MERGING),
    )
    found = await cur.fetchone()
    return None if found is None else (str(found[0]), str(found[1]))


async def _open(deliverer: Any, item: Candidate, pull: Pull) -> bool:
    """Finish a `merging` row (module docstring, step 5); True when there was one."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        found = await opened_merge(conn, item)
    if found is None:
        return False
    base_sha, merge_sha = found
    async with env.transaction() as conn:
        if pull.head_sha != merge_sha:  # the branch never moved to the merge: nothing happened
            await drop(conn, item, base_sha)
            return False
        await settle(conn, item, base_sha, STALE)  # moved, the import is unknown: the notice asks for a checkout
        row = await stored(conn, item, base_sha)
    assert row is not None
    await _hand_over(deliverer, item, Pull(pull.branch, pull.head_sha, pull.base_ref, base_sha, base_sha), row)
    _line(env, f"acted session_id={item.session_id} outcome={STALE} conflicts=0")
    return True


async def _hand_over(deliverer: Any, item: Candidate, pull: Pull, row: Row) -> None:
    env: SessionEnv = deliverer.env
    notice = prompt_id(item, pull.base_sha, row.created_at)
    if await notify(deliverer, item.session_id, notice, notice_text(row, item, pull)):
        async with env.transaction() as conn:
            query = f"UPDATE runner.branch_keeper SET notified_at = now() WHERE {ROW_WHERE}"
            await conn.execute(query, (*item.key(), pull.base_sha))


# -- the round -------------------------------------------------------------------------------------------------------


async def _client_data(
    env: SessionEnv, session: LocalSession, actor: str
) -> tuple[Any, dict[str, Any], WorkgroupSettings]:
    async with env.transaction() as conn:
        settings = await workgroup_settings.load(conn, env.storage_key, session.wg_id)
    operation = cast(Any, Stand(actor))
    try:
        found = await identity.resolve(PrecheckRequest(env.context, operation, session, settings, {}))
    except (CheckFailed, HubTransportError):
        raise Skip("identity") from None
    if found is None:
        raise Skip("identity")
    return operation, found.data(), settings


async def keep(deliverer: Any, item: Candidate) -> str | None:
    """One candidate (module docstring, "One round"); the outcome acted on, None for nothing new."""
    env: SessionEnv = deliverer.env
    if _github_waiting(env.context):
        raise Skip("github_waiting")  # held steps of persons ask GitHub first after the reset (HOT-52)
    async with env.transaction() as conn:
        session = await records.get(conn, item.session_id)
        actor = None if session is None else await acting.turn_actor(conn, item.session_id)
    if session is None or session.state not in ACTIVE:
        return None
    if actor is None:
        raise Skip("no_actor")
    operation, data, settings = await _client_data(env, session, actor)
    if not settings.allows(item.repo):
        raise Skip("repo_not_allowed")
    caller = quota.CALLER.set(("keeper", item.session_id))
    try:
        async with ops.identity_client(env.context, operation, data) as client:
            signer = await signer_of(env, operation, data)
            return await _keep(deliverer, session, item, client, Round(settings, signer))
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


@dataclass(frozen=True)
class Round:
    """What a round knows of the candidate's workgroup and identity."""

    settings: WorkgroupSettings
    signer: Signer | None


async def unnotified(conn: AsyncConnection[Any], item: Candidate) -> tuple[str, Row] | None:
    """`(base_sha, row)` of a finished row of the candidate whose notice was not handed over yet (any base tip: after
    a merge the branch is up to date with the base it merged)."""
    cur = await conn.execute(
        "SELECT base_sha FROM runner.branch_keeper WHERE session_id = %s AND repo = %s AND number = %s"
        " AND notified_at IS NULL AND outcome <> %s ORDER BY created_at DESC LIMIT 1",
        (*item.key(), MERGING),
    )
    found = await cur.fetchone()
    if found is None:
        return None
    row = await stored(conn, item, str(found[0]))
    assert row is not None
    return str(found[0]), row


async def _settled(deliverer: Any, item: Candidate, pull: Pull) -> tuple[bool, str | None]:
    """`(True, outcome)` when the round has nothing to compute: a `merging` row finished, a notice handed over late,
    the branch up to date or the base tip acted on already; `(False, None)` otherwise."""
    env: SessionEnv = deliverer.env
    memory = seen(env.context)
    if await _open(deliverer, item, pull):
        return True, STALE
    async with env.transaction() as conn:
        waiting = await unnotified(conn, item)
        acted = await stored(conn, item, pull.base_sha)
    if waiting is not None:  # a notice that could not be handed over before (a prompt came first, no VM)
        base_sha, row = waiting
        await _hand_over(deliverer, item, Pull(pull.branch, pull.head_sha, pull.base_ref, base_sha, base_sha), row)
        return True, None
    if pull.merge_base_sha == pull.base_sha or acted is not None:
        # up to date, or acted on and told: nothing to do until the base moves again - one ref read per round (HOT-52)
        memory[item.key()] = (pull.base_ref, pull.base_sha)
        return True, None
    return False, None


def _github_waiting(context: Any) -> bool:
    """Operations of the daemon's pipeline wait for GitHub (its quota or an answer, `Pipeline.github_waiting`)."""
    from agent_runner.operations.pipeline import existing  # noqa: PLC0415 - the pipeline imports this package

    pipeline = existing(context)
    return pipeline is not None and pipeline.github_waiting()


async def _keep(
    deliverer: Any, session: LocalSession, item: Candidate, client: GitHubClient, about: Round
) -> str | None:
    env: SessionEnv = deliverer.env
    if client.low():
        raise Skip("quota_low")  # steps a person waits for keep the rest of the account's quota (HOT-52)
    memory = seen(env.context)
    if await _unchanged(client, item, memory.get(item.key())):
        return None
    pull = await read(client, item.repo, item.number)
    if pull is None or protected(pull.branch, about.settings.protected_branches):
        memory.pop(item.key(), None)
        return None
    done, outcome = await _settled(deliverer, item, pull)
    if done:
        return outcome
    name = f"keeper-{item.session_id}-{item.number}"
    scratch = await bulkio.run(snapshot.fresh, env.context, name)
    try:
        outcome, sha, paths = await act(
            deliverer, session, item, client=client, pull=pull, scratch=scratch, signer=about.signer
        )
    finally:
        await bulkio.run(snapshot.remove, env.context, name)
    async with env.transaction() as conn:
        await record(conn, item, pull, outcome=outcome, merge_sha=sha, paths=paths)  # a merge's row is written
        row = await stored(conn, item, pull.base_sha)
    assert row is not None
    await _hand_over(deliverer, item, pull, row)
    _line(env, f"acted session_id={item.session_id} outcome={outcome} conflicts={len(paths)}")
    return outcome


async def _one(deliverer: Any, item: Candidate) -> None:
    env: SessionEnv = deliverer.env
    try:
        await keep(deliverer, item)
    except Skip as skip:
        _line(env, f"skipped session_id={item.session_id} reason={skip}")
    except GitHubError as exc:
        reason = "rate_limited" if exc.kind == "rate_limited" else f"github_{exc.kind}"
        _line(env, f"skipped session_id={item.session_id} reason={reason}")
    except (OperationFailed, RunnerError, GuestError) as exc:
        _line(env, f"failed session_id={item.session_id} error={type(exc).__name__}")


async def run_once(deliverer: Any) -> None:
    """One round over every candidate (module docstring), all candidates side by side: a slow one delays no other,
    and none holds the session's lock for longer than its switch."""
    env: SessionEnv = deliverer.env
    async with env.transaction() as conn:
        found = await candidates(conn)
    await asyncio.gather(*(_one(deliverer, item) for item in found))
