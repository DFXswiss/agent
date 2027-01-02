"""Context checkpoints of main sessions and the final archive of subagents (ADR-072 sections 2-4 and 6;
decisions/KOR-33.md, review KOR-33 nos. 2, 7, 8, 11 and 12; ADR-5806 step 4).

A subagent's end makes one export due, which is taken, sealed and sent by the steps below; `final_archive` says what
differs for it (once at its end, kept per conversation, reported to the hub, the guest released afterwards).

A checkpoint becomes due (`runner.context_session.due_at`) when the guest reports `idle`, `suspended`, `stopped` or
`failed` for a main session (`session_state.py`), every `interval_s` while it is `working` (`mark_periodic`; counted
from the start of the turn - the guest's `prompt_accepted` - after a taken checkpoint, `store.working_since`, so a
turn gets no periodic checkpoint for the idle time before it), and for
every main session of a VM that is about to be stopped, deleted or replaced (`flush_vm`, the VM extension point of
`vm_retire.py`). Export and upload are separate:

**Export** (`take`, `round`): up to `EXPORTS_AT_ONCE` due checkpoints are taken at the same time, each under its
session's lock (`ContextEnv.session_lock`) - one checkpoint per session at a time. Under the lock, right before the
export, the take reads the request again (`store.current`): one taken or dropped meanwhile (`round` and `flush_vm`
may list the same session) ends the take (`settled`), one that failed meanwhile keeps its backoff (`postponed`; only
`flush_vm`, the last chance before the VM goes, tries it all the same), and a request marked while the take waited is
coalesced into it (the export holds it). A request marked after that read, while the export runs (the end of a turn
during a periodic export), has a later number (`store.DueSession.due_seq`) and stays due, so the next round
takes the turn's end:

1. the session's VM must run. A VM that exists but does not run (stopped, stopping) keeps the request due without
   counting an attempt until it runs again or is deleted (`store.due` leaves such requests out); a session that is
   unknown here or whose VM is deleted ends the request (`dropped`), and so does a subagent's while the hub takes no
   archive of one (`final_archive.HUB_WITHOUT`);
2. the guest streams the archive (`POST /v1/sessions/{id}/context/export` with the workspace and transcript limits
   and, for a guest with `CONTEXT-NO-WORKSPACE`, the trees of the session's repositories, `gittree.tips`, against
   which it counts what git does not hold) into a scratch file of the runner's `tmp/` (0700, removed afterwards).
   The file is written in the threads of `bulkio` (HOT-49): a blocking write in the event loop's thread held the
   whole daemon for seconds;
3. `archive.inspect` checks it with the untrusted-archive rules - in a worker process (`offload`, HOT-40: in a thread
   its pure-Python walk over tens of thousands of members held the interpreter lock the event loop needs), the other
   CPU or disk bound steps - sealing, reading cached chunks, removing the scratch directory and evicted objects - in
   the threads of `bulkio` (review no. 8, HOT-49) - and its `context.json` must name this session and
   task; an archive whose content is unchanged (`Context.content_sha256`, review no. 11: the transcript and, since
   the ADR-072 addendum of 2026-12-12, `unsaved`) ends here (`identical`) - only when the state of the checkpoint it
   equals is known (an older guest's: `DueSession.archive_state`), which it writes again; else it is taken anew.
   Before that, a `working` session whose conversation ends with a final answer
   (`Context.turn_ended`) and did not change since its export before (`Context.conversation_sha256`, the conversation
   file alone; `_watch_turn`) may wait for input while it counts as working - the end of its turn never arrived. The
   runner asks its guest to end that turn (`_missed_end`, control action `end_turn`, only a guest that has it): the
   guest checks it under the pane's lock - the session is `working` there, its conversation ends with a final answer
   and was quiet for a minute, the pane shows an input box and no running turn - and only then reports `idle`
   itself, without a key into the pane. That `idle` reaches the runner through the journal like every end of a turn,
   so the instructions that wait for the session are delivered. Only this shape of a missed end is noticed: a turn
   whose conversation ends with a prompt or a tool result is left to the watchdogs, and a subagent is exported only
   after its end;
4. no workspace - the hub stores no copies of code (rule E-67, ADR-072 addendum 2026-12-12, ADR-111 section 1):
   `gitpart.strip` writes every archive again without any `work/` member (an older guest still exports its workspace;
   its unsaved files are counted from it first) and without Claude Code's file history (`gitpart.HISTORY`), with
   `git.json` v2, the reference of the session's repositories (`gittree.tips`: repository, branch, the newest pushed
   commit and an unpushed one after it). Nothing goes into the device's blob store any more. The checkpoint's state
   is `git` when git holds the whole workspace and `git_unsaved` otherwise (`archive.git_state`; a paused session
   with unsaved work holds a switch of its VM to a new golden, `store.checkpoint_holds`). The log line
   `checkpoint_taken` carries the measurement (`workspace_bytes`, `history_bytes`, `unsaved`, ...);
5. gzip, pieces of `archive.PIECE_BYTES` (256 KiB), each sealed with `k_ctx` of a new object (UUIDv7, random salt)
   under the **current** epoch key of the workgroup (`runner.scope_key`), written to the cache; the manifest is signed
   with the device key and the object recorded `sealed` together with the content hash (one transaction); the upload
   task is woken. That transaction first asks again whether the session may have a checkpoint (`store.storable`): one
   that became the main orchestrator during the export, or whose task was wiped meanwhile, gets none, and the sealed
   pieces leave the cache (`_record`).

Export failures: a guest refusal (`not_found`: no such session - or a guest without the export route, which answers
the same, HOT-24; `state_conflict`: no conversation yet; `size_exceeded`: transcript over its limit) drops this request
with a log line; an unreachable guest or a missing epoch key postpones it with backoff, at most `MAX_ATTEMPTS` times.
Every refusal names the guest's cause (`cause=`, the error's `detail.cause`; `unknown` from an older guest, which
answered every failure of its export `unavailable` without one - on 2026-12-03 eight such attempts were dropped and
nothing told why -, or for an error the guest does not name). A dropped request does not let a VM go without the
checkpoint: the switch to a new golden and a requested `vm replace` hold the VM while a session that worked has none
(`store.checkpoint_holds`: `checkpoint_due`, `checkpoint_missing`) and make it due again
(`vm.golden_switch.REFRESHABLE`).
A refused archive (`ArchiveInvalid`) is dropped - among them `context_incomplete`, a conversation without a complete
turn: nothing to save yet (the guest's export waits for a quiet transcript and refuses such a conversation itself,
`state_conflict`; this check also holds against an older guest). A guest refusal `unavailable` (a passing fault of
the guest) is postponed like an unreachable guest. What a drop means is stored (`store.drop_due`, HOT-24, ADR-093
addendum): `nothing` for `state_conflict`/`context_incomplete` of a session that never had a checkpoint here (nothing
to save: it holds no VM); `impossible` with the reason (`export_refused:not_found` - also a guest without the export
route -, `export_refused:size_exceeded`) for a refusal that stays as long as the guest stays - the session is not made
due again until it worked again; `dropped` for everything else (the session or its VM is gone, the attempts ran out,
another refusal), which a later request may still end. A refusal for the conversation alone names whether git holds the
workspace (`WORKSPACE_CAUSES`), which is kept as the answer of this rest (`contexts.rest`). In both paths `git` is that
answer only when the file modes were compared as well as the contents (`Checkpointer._trees`).

**Upload** (`upload`, `upload_round`, its own loop in the daemon task so a long upload never delays an export):
`PUT /v1/device/contexts/{object}/chunks/{i}` from the first chunk the hub has not confirmed, then `POST .../commit`;
`committed` afterwards. A transport failure, `unavailable` or `rate_limited` is retried with backoff (`retry_delay`).
`not_found` for the very first chunk means a hub without the route (or without the session): the object is
`refused` and stays local - such a hub gets no uploads, the device keeps the newest checkpoint of each task (review
no. 12). `not_found` after the hub had accepted chunks of the object, or a commit refused for missing chunks, means
the hub expired the interrupted upload (6 h): the object is `refused` (the local copy stays) and the session's
checkpoint becomes due again, so a new object with a new ID is uploaded (review no. 7); of a session that is exported
no more because it was the main orchestrator or may have been (`store.sent_again`), the cached archive goes up again as
a new object, with the time of its checkpoint. Any other refusal
(`quota_exceeded`, `size_exceeded`, `forbidden`, ...) ends the object `refused` and keeps the local copy (log line
`upload_refused`; a restore on this device still uses it, review no. 6). A missing commit never makes a checkpoint
visible: the hub lists only committed objects. Every chunk names the object's sealed `size` when the last desired
state carries the section `contexts` (`declares_size`): such a hub refuses an object above its limit at the first
chunk sent, before it stores anything of it (ADR-111, addendum "a refused checkpoint stores nothing"). An older hub
gets no `size` (it would refuse the unknown field) and refuses only the chunk that crosses its limit, as before.
A `quota_exceeded` of scope `object` names the hub's limit of one checkpoint (`detail.quota.limit`, 32 MiB by default,
ADR-111 addendum 2026-12-08); the runner keeps it for that session (`ContextEnv.object_limits`), and a later
checkpoint of the session whose sealed size is above it is not sent at all: it ends `refused` the same way, with the
log line `upload_skipped` (on 2026-12-09 every periodic checkpoint of such a session sent 30 MiB before the hub
refused it, every 10 minutes). Another session's first checkpoint over the limit is still sent, so the hub audits it.

**Cache** (`evict`, review no. 12): the newest object of every task is always kept; an older object of a task is
removed once it is no longer being uploaded (committed, refused or fetched); then, while the cache is over
`cache_bytes`, the oldest remaining objects that are not the newest of their task go, whatever their state. A cache
that is still over the limit with only the newest objects is logged (`cache_full`). The final archive of a subagent
(`StoredObject.child`) is no object of its task here: it leaves the cache once the hub holds it, and until then the
newest one of each subagent is kept like the newest of a task - the only copy is never removed for room.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import json
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from psycopg import AsyncConnection

from agent_runner import bulkio, sealfile
from agent_runner.contexts import archive, final_archive, gitpart, gittree, offload, store
from agent_runner.contexts.env import ContextEnv
from agent_runner.contexts.store import DueSession, StoredObject
from agent_runner.crypto import context as crypto
from agent_runner.crypto.encoding import b64u_decode, b64u_encode
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.ids import uuid7
from agent_runner.crypto.kdf import SALT_BYTES
from agent_runner.errors import RunnerError
from agent_runner.github import gitobj
from agent_runner.guestlink.errors import GuestError, GuestRefused
from agent_runner.orgs.keys import load_scope_key
from agent_runner.sessions import records
from agent_runner.subagents import guest_features
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.taskwipe import folders
from agent_runner.vm import records as vm_records

MAX_ATTEMPTS = 8
WORKING = "working"
END_TURN = "end_turn"
"""The guest's control action that ends a turn whose end never arrived (`_missed_end`, `guest_features.END_TURN`)."""
BACKOFF_BASE_S = 5.0
BACKOFF_CAP_S = 3600.0
EXPORTS_AT_ONCE = 4
RETRY_CODES = frozenset({"not_found", "unavailable", "rate_limited"})
"""Hub refusals a pull-request registration retries (`prlinks`)."""
UPLOAD_RETRY_CODES = frozenset({"unavailable", "rate_limited"})
EXPIRED_POINTERS = frozenset({"/manifest/chunks", "/manifest/size", "/manifest/digest"})
"""Commit refusals (`request_invalid` at these pointers) that mean the hub no longer holds every chunk."""
TREE_DIRS_MAX = 1000
"""The most repository directories the guest's export request takes (`trees.maxItems` of
`contracts/guest/session-context-export.request.json`)."""
TREE_FILES_MAX = 100_000
"""The most paths of all trees one export request carries: the request's per-tree limit (`files.maxProperties`) and
a body well within the guest's `EXPORT_REQUEST_BYTES`."""
TREE_REQUEST_BYTES = 48 * 1024 * 1024
"""The most bytes the body of one export request with its trees may take (`offload.export_body`): the guest's body
limit `EXPORT_REQUEST_BYTES` (64 MiB, `agent_guest.control_routes.context`) with a margin. Above it (long paths),
with the file modes in the shortest form the guest takes, the trees are not sent and the checkpoint is taken without a
count, like above `TREE_FILES_MAX`."""
SIZE_SECTION = "contexts"
"""The section of `GET /v1/device/state` by which a hub says it takes the object's `size` with a chunk."""


def declares_size(desired: Mapping[str, Any] | None) -> bool:
    """Whether the desired state names the section `contexts` with an `api` of 1 or more (module docstring)."""
    found = None if desired is None else desired.get(SIZE_SECTION)
    api = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(api, int) and not isinstance(api, bool) and api >= 1


EXCLUDE_FIELD = "exclude"
"""The field of the section `contexts` with the hub's rule of what a checkpoint leaves out (ADR-072 addendum
2026-12-12: the hub stores no pictures)."""


def exclude_rule(desired: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The hub's `contexts.exclude` of the desired state, passed on unchanged with every export order (the guest
    checks it against its contract); None when the hub sent none - then no export is ordered (`decision_missing`)."""
    found = None if desired is None else desired.get(SIZE_SECTION)
    rule = found.get(EXCLUDE_FIELD) if isinstance(found, Mapping) else None
    return dict(rule) if isinstance(rule, Mapping) else None


def retry_delay(attempts: int) -> float:
    """5 s doubling per failed attempt, at most one hour."""
    return float(min(BACKOFF_CAP_S, BACKOFF_BASE_S * 2 ** min(attempts, 20)))


async def current_key(conn: AsyncConnection[Any], storage_key: bytes, wg_id: str) -> tuple[int, bytes] | None:
    """The newest epoch of the workgroup whose key the device holds, with the opened key."""
    cur = await conn.execute("SELECT max(epoch) FROM runner.scope_key WHERE scope = 'wg' AND scope_id = %s", (wg_id,))
    row = await cur.fetchone()
    epoch = None if row is None else row[0]
    if epoch is None:
        return None
    key = await load_scope_key(conn, storage_key, "wg", wg_id, int(epoch))
    return None if key is None else (int(epoch), key)


class _Stop(Exception):
    """No checkpoint now: the request is dropped (with its outcome and the reason an `impossible` one is stored with,
    `store.drop_due`), postponed with backoff, or waits for its VM."""

    def __init__(
        self,
        why: str,
        *,
        postpone: bool = False,
        wait: bool = False,
        outcome: str = "dropped",
        reason: str | None = None,
        workspace: str | None = None,
        release: bool = False,
        undecided: bool = False,
    ) -> None:
        super().__init__(why)
        self.why = why
        self.postpone = postpone or undecided
        self.undecided = undecided
        """Postponed without a count: nothing was tried, the hub's answer is not known yet (`decision_missing`)."""
        self.wait = wait
        self.outcome = outcome
        self.reason = reason
        self.workspace = workspace
        """What the refusal said of the workspace (`WORKSPACE_CAUSES`), None for nothing."""
        self.release = release or outcome == "nothing"
        """A subagent's guest is told to let the session go (`final_archive.release`): nothing of it will ever be
        exported - the guest has no conversation to save, or the hub takes no archive of a subagent."""


WORKSPACE_CAUSES = {"workspace_clean": "git", "workspace_unsaved": "git_unsaved"}
"""The causes with which a guest that refuses an export for its conversation says whether git holds the workspace
(ADR-4681 section 8) → the workspace state (`context_session.workspace_state`)."""
NOTHING_REFUSALS = frozenset({"state_conflict"})
"""Guest refusals of an export that mean: no complete turn to save yet."""
NOTHING_ARCHIVES = frozenset({"context_incomplete"})
"""Archive refusals that mean the same."""
IMPOSSIBLE_REFUSALS = frozenset({"not_found", "size_exceeded"})
"""Guest refusals that stay as long as the guest stays: the guest does not know the session or has no export route
(both `not_found`), or the transcript is over its limit (it only grows). HOT-24."""
RETRY_REFUSALS = frozenset({"unavailable"})
"""Guest refusals of a passing fault (a file that changed while it was read, an error of the handler): postponed."""


def _ended(code: str, why: str, *, nothing: frozenset[str], first: bool, workspace: str | None = None) -> _Stop:
    """A request that ends for good: `nothing` to save (no complete turn, and the session never had a checkpoint,
    `first`), `impossible` on this VM for a refusal in `IMPOSSIBLE_REFUSALS`, else `dropped` (HOT-24, ADR-093
    addendum), each with what the refusal said of the `workspace`."""
    if code in nothing and first:
        return _Stop(why, outcome="nothing", workspace=workspace)
    if code in IMPOSSIBLE_REFUSALS:
        return _Stop(why, outcome="impossible", reason=f"export_refused:{code}", workspace=workspace)
    return _Stop(why, workspace=workspace)


class _TreesRefused(Exception):
    """The guest refused an export request that carried trees with `size_exceeded`: the body may have been too large
    for it (`EXPORT_REQUEST_BYTES`), which says nothing about the conversation - the export is asked again without the
    trees, and only a refusal of that request counts (`IMPOSSIBLE_REFUSALS`)."""


class _ChunkGone(Exception):
    """A cached chunk is missing or no longer opens, so its archive cannot be sealed again (`_seal_again`)."""


@dataclass
class _Sealed:
    hashes: list[bytes] = field(default_factory=list)
    size: int = 0


def _reference(tip: gittree.Tip) -> gitpart.Reference:
    """The reference a checkpoint carries of one repository directory (`gitpart.Reference`): with an unpushed commit
    its branch is the one that commit was made for (the push target), else the branch of the newest push."""
    base, head = tip.base, tip.head
    if head is None:
        return gitpart.Reference(base.dir, base.repo, base.branch, base.commit)
    return gitpart.Reference(base.dir, base.repo, head.branch, base.commit, head.commit)


async def _strip(
    tar: Path,
    target: Path,
    tips: list[gittree.Tip],
    limits: Any,
    *,
    count: bool = True,
    exclude: Mapping[str, Any] | None = None,
) -> gitpart.Stripping:
    """`gitpart.strip` of the exported archive `tar` into `target` with the session's references (in a worker);
    `count` False: the guest got no trees, so nothing unsaved was counted - more than `TREE_DIRS_MAX` directories or
    `TREE_FILES_MAX` paths, a body over `TREE_REQUEST_BYTES`, a tree the runner does not know (`Checkpointer._trees`),
    or the export asked again without them after a `413 size_exceeded` (`Checkpointer._export_with`); 05-runner.md
    section 3.6. `exclude`: the hub's rule for the archive of a guest without `CHECKPOINT-EXCLUDE`, whose conversation
    still holds its pictures (ADR-072 addendum 2026-12-12, `gitpart.strip`)."""
    references = [_reference(tip) for tip in tips]
    # stored form: decoded in the worker, never on the loop; an unknown tree is no tree (nothing is counted then)
    trees = {tip.base.dir: tip.packed for tip in tips if tip.known}
    return await offload.strip(
        tar, target, references, trees, limits, count=count, seal=sealfile.seal_for(tar), exclude=exclude
    )


def _expired(refused: HubRefusal, *, commit: bool, started: bool) -> bool:
    """Whether a refusal means the hub expired an interrupted upload (see the module docstring)."""
    if refused.code == "not_found":
        return commit or started
    pointers = refused.detail.get("pointers")
    return (
        commit
        and refused.code == "request_invalid"
        and isinstance(pointers, list)
        and any(pointer in EXPIRED_POINTERS for pointer in pointers)
    )


def _object_limit(refused: HubRefusal) -> int | None:
    """The limit of one checkpoint a `quota_exceeded` of scope `object` names (`detail.quota`), else None."""
    quota = refused.detail.get("quota")
    if refused.code != "quota_exceeded" or not isinstance(quota, dict) or quota.get("scope") != "object":
        return None
    limit = quota.get("limit")
    return limit if isinstance(limit, int) and not isinstance(limit, bool) and limit > 0 else None


class Checkpointer:
    def __init__(self, env: ContextEnv) -> None:
        self.env = env

    # -- one checkpoint ------------------------------------------------------------------------------------------

    async def take(self, due: DueSession, *, last: bool = False) -> str:
        """`taken`, `identical`, `postponed`, `dropped` or `waiting` (see the module docstring); `settled` when the
        request was taken or dropped while this take waited (`round` and `flush_vm` may list the same session). A
        request that failed while this take waited is not tried before its next time, unless this is its `last` chance
        (`flush_vm`)."""
        async with self.env.session_lock(due.session_id):
            fresh = await self._as_now(due, last=last)
            if isinstance(fresh, str):
                return fresh
            due = fresh
            try:
                stored = await self._checkpoint(due)
            except _Stop as stop:
                if stop.wait:
                    return "waiting"
                if stop.postpone:
                    return await self._postpone(due, stop.why, counted=not stop.undecided)
                result = await self._drop(due, stop.why, stop.outcome, stop.reason, stop.workspace)
                if stop.release:
                    await self._release(due.session_id)
                return result
            # sealed in the cache, or unchanged since it was: a subagent's guest needs nothing of the session any more
            await self._release(due.session_id)
        if stored is None:
            return "identical"
        self.env.upload_wake.set()
        return "taken"

    async def _release(self, sid: str) -> None:
        """Let an ended subagent go on its guest (`final_archive.release`); nothing for a main session, whose guest
        removes it by its export alone, and nothing while the VM does not run. Never fails the take."""
        env = self.env
        try:
            async with env.sessions.transaction() as conn:
                session = await records.get(conn, sid)
            if session is None or session.depth == 0 or session.vm_id is None:
                return
            vm = await vm_records.get(env.db, session.vm_id)
            if vm is not None and vm.state == "running":
                await final_archive.release(env, session, vm)
        except Exception as exc:
            env.line(f"archive_release_failed session_id={sid} error={type(exc).__name__}")

    async def _as_now(self, due: DueSession, *, last: bool) -> DueSession | str:
        """The request as it is now, under the lock and right before the export: a request marked since `due` was listed
        is coalesced into this take (the export holds it), not left due for a second export. `settled` or `postponed`
        when nothing is to be taken now (`take`)."""
        async with self.env.sessions.transaction() as conn:
            fresh = await store.current(conn, due.session_id)
            waits = not last and await store.postponed(conn, due.session_id, self.env.now())
        if fresh is None:
            return "settled"
        return "postponed" if waits else fresh

    async def _checkpoint(self, due: DueSession) -> StoredObject | None:
        """The new object, None for an unchanged archive; `_Stop` when no checkpoint is taken now."""
        env = self.env
        sid = due.session_id
        session, vm = await self._exportable(sid)
        # the hub's rule of what the checkpoint leaves out: to the guest with the order, else applied by `strip`
        ordered, applied = await self._exclude(vm.id)
        tips, body, counted, modes = await self._trees(sid, vm.id, ordered)
        # sealed with the task's key (`sealfile`, ADR-776 section 2b)
        scratch = await bulkio.run(bulkio.make_scratch, env.scratch, session.task_id, "ctx-")
        try:
            tar = scratch / "context.tar"
            # the session folder's key: an ended session's folder is locked after a restart of its VM (ADR-776 4)
            folder_key = await folders.folder_key(env.db, session)
            if not await self._export_with(
                due, vm, tar, folder_key, body=body, repos=len(tips), exclude=ordered, modes=modes
            ):
                counted = False
            limits = archive.limits_for(env.transcript_bytes, env.workspace_bytes)
            try:
                found = await offload.inspect(tar, limits, seal=sealfile.seal_for(tar))
            except archive.ArchiveInvalid as invalid:
                why = f"archive_invalid code={invalid.code}"
                first = await self._first(due)
                raise _ended(invalid.code, why, nothing=NOTHING_ARCHIVES, first=first) from None
            if found.session_id != sid or found.task_id != session.task_id:
                raise _Stop("archive_invalid code=context_invalid")
            await self._watch_turn(session, vm, found)
            # identical: the state of the checkpoint it equals, written again over a `dropped` of a request in between
            # (an older guest's is known only after `strip`: the one stored with it; unknown - taken anew)
            same = found.workspace_state if found.workspace == gitpart.WORKSPACE_NONE else due.archive_state
            unchanged = found.content_sha256 == due.archive_sha256 and same is not None
            if unchanged and session.depth != 0 and not await self._held(session):
                env.line(f"archive_sealed_again session_id={sid}")  # the copy sealed before is gone: a new object
                unchanged = False
            if unchanged and same is not None:
                async with env.sessions.transaction() as conn:
                    await self._storable(conn, sid)
                    await store.taken(
                        conn,
                        sid,
                        due_seq=due.due_seq,
                        sha256=found.content_sha256,
                        workspace=same,
                        at=env.now(),
                        modes=modes,
                    )
                env.line(f"checkpoint_identical session_id={sid}")
                return None  # a subagent's archive of this content was reported when it was sealed
            async with env.sessions.transaction() as conn:
                key = await current_key(conn, env.sessions.storage_key, session.wg_id)
            if key is None:
                raise _Stop("key_missing", postpone=True)
            # no workspace, no file history, the reference of the repositories (ADR-072 addendum 2026-12-12); the
            # conversation of a guest without the hub's rule without its pictures (the same day's addendum)
            sealed_tar = scratch / "stripped.tar"
            stripping = await _strip(tar, sealed_tar, tips, limits, count=counted, exclude=applied)
            state = archive.git_state(stripping.unsaved)
            stored = await bulkio.run(self._seal, session, key, sealed_tar)
            references = [_reference(tip).json() for tip in tips]
            if session.depth != 0:
                # marked only now: `_new_object` builds every object alike, and the row is written with the mark
                stored = replace(stored, child=True)
            counted_files = None if stripping.unsaved is None else stripping.unsaved.files
            await self._record(
                due,
                stored,
                sha256=found.content_sha256,
                workspace=state,
                references=references,
                modes=modes,
                unsaved=counted_files,
            )
        finally:
            await bulkio.run(bulkio.remove_scratch, scratch)
        env.line(
            f"checkpoint_taken session_id={sid} object_id={stored.object_id} chunks={stored.manifest['chunks']}"
            f" bytes={stored.bytes} workspace={state} {stripping.line()}"
        )
        return stored

    async def _held(self, session: records.LocalSession) -> bool:
        """Whether the archive sealed before for the subagent still exists, so its guest may let the session go after
        an unchanged export: the hub holds it (`committed`), or the cache holds every chunk of it. An archive without a
        row here counts as gone: the cache drops the row of a committed one, and sealing it once more costs an upload,
        while a wrong answer costs the only copy."""
        async with self.env.sessions.transaction() as conn:
            newest = await store.newest_object(conn, session.id)
        if newest is None:
            return False
        return newest.state == "committed" or await bulkio.run(self._whole, newest)

    def _whole(self, obj: StoredObject) -> bool:
        """Whether the cache holds the sealed object as its manifest names it (runs in a worker thread)."""
        hashes = []
        for index in range(int(obj.manifest["chunks"])):
            sealed = self.env.cache.read_chunk(obj.task_id, obj.object_id, index)
            if sealed is None:
                return False
            hashes.append(crypto.chunk_hash(sealed))
        return crypto.digest_of_hashes(hashes) == str(obj.manifest["digest"])

    async def _exportable(self, sid: str) -> tuple[records.LocalSession, vm_records.VmRow]:
        """The session and its running VM; `_Stop` when nothing can be exported now."""
        env = self.env
        async with env.sessions.transaction() as conn:
            session = await records.get(conn, sid)
        if session is None:
            raise _Stop("session_gone")
        child = session.depth != 0
        if child and final_archive.takes(env.sessions.desired) is None:
            # before anything is decided about the subagent: no reason is reported and no guest released on a guess
            raise _Stop("decision_missing cause=contexts.api", undecided=True)
        if child and session.vm_id is None:
            raise _Stop("never_started")  # no guest ever held it: nothing to archive, and the hub learns why
        vm = None if session.vm_id is None else await vm_records.get(env.db, session.vm_id)
        if vm is None or vm.state == "deleted":
            raise _Stop("vm_gone")
        if vm.state != "running":
            raise _Stop("vm_not_running", wait=True)
        if child:
            await self._archivable(session)
        return session, vm

    async def _archivable(self, session: records.LocalSession) -> None:
        """`_Stop` when no final archive of the subagent can be taken now (`final_archive`), asked before the export,
        so nothing is exported that could not be sealed. A hub that names an API before `final_archive.ARCHIVE_API`
        takes no archive of a subagent: the request ends and the guest lets the session go, as before ADR-5806 step 4
        (a hub that named none yet: `_exportable`). Without the key of the workgroup the request is postponed."""
        env = self.env
        if final_archive.takes(env.sessions.desired) is False:
            raise _Stop(final_archive.HUB_WITHOUT, release=True)
        async with env.sessions.transaction() as conn:
            key = await current_key(conn, env.sessions.storage_key, session.wg_id)
        if key is None:
            raise _Stop("key_missing", postpone=True)

    async def _storable(self, conn: AsyncConnection[Any], sid: str) -> None:
        """`_Stop` when the session became the main orchestrator since `_as_now` (`store.storable`, 05-runner.md
        section 17.6), or its task was wiped (`session_gone`): its checkpoint is dropped, whatever the export held. The
        answer holds until the transaction of `conn` ends."""
        if not await store.storable(conn, sid):
            gone = await records.get(conn, sid) is None
            raise _Stop("session_gone" if gone else "orchestrator_session")

    async def _record(
        self,
        due: DueSession,
        stored: StoredObject,
        *,
        sha256: str,
        workspace: str,
        references: list[dict[str, Any]],
        modes: bool,
        unsaved: int | None = None,
    ) -> None:
        """Record the sealed object for the upload and its request as taken, in one transaction; the cached chunks of
        an object that may not be stored go (`_storable`). The final archive of a subagent (`stored.child`) is
        reported to the hub in the same transaction (`final_archive.report`: `taken`, with the files git does not
        hold, `unsaved`, None when they were not counted)."""
        env = self.env
        try:
            async with env.sessions.transaction() as conn:
                await self._storable(conn, due.session_id)
                await store.insert_object(
                    conn,
                    manifest=stored.manifest,
                    sig=stored.sig,
                    source="local",
                    state="sealed",
                    size=stored.bytes,
                    at=env.now(),
                    child=stored.child,
                )
                if stored.child:
                    await final_archive.report(
                        env,
                        conn,
                        task_id=stored.task_id,
                        session_id=stored.session_id,
                        state=final_archive.TAKEN,
                        unsaved=unsaved,
                        object_id=stored.object_id,
                    )
                await store.taken(
                    conn,
                    due.session_id,
                    due_seq=due.due_seq,
                    sha256=sha256,
                    workspace=workspace,
                    at=env.now(),
                    references=references,
                    modes=modes,
                )
        except _Stop:
            await bulkio.run(env.cache.remove, stored.object_id)
            raise

    async def _exclude(self, vm_id: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """The hub's rule of what the checkpoint leaves out (`exclude_rule`, ADR-072 addendum 2026-12-12: the hub stores
        no pictures) as `(ordered, applied)`: for a guest that applies it (`guest_features.EXCLUDE`) the rule goes with
        the order (`ordered`); a guest of an older golden knows no rule, so `strip` applies it to the archive
        (`applied`). Postponed when the hub sent no rule: the device keeps no rule of its own (`decision_missing`)."""
        env = self.env
        exclude = exclude_rule(env.sessions.desired)
        if exclude is None:
            raise _Stop("export_refused error=decision_missing cause=contexts.exclude", postpone=True)
        async with env.sessions.transaction() as conn:
            ruled = await guest_features.current_guest(conn, vm_id, guest_features.EXCLUDE)
        return (exclude, None) if ruled else (None, exclude)

    async def _trees(
        self, sid: str, vm_id: str, exclude: Mapping[str, Any] | None = None
    ) -> tuple[list[gittree.Tip], bytes | None, bool, bool]:
        """The session's repositories (`gittree.tips`, their trees left packed), for a guest with
        `CONTEXT-NO-WORKSPACE` the body of the export request with the trees it counts the unsaved files against (None
        for an older guest: `strip` counts them), and whether the unsaved files are counted at all. The body is built
        once in a worker process (`offload.export_body`) and sent as it is: the trees - up to 100 000 paths - are never
        decoded or encoded on the event loop. Trees above the guest's request limits (`TREE_DIRS_MAX` directories,
        `TREE_FILES_MAX` paths in all, `TREE_REQUEST_BYTES` encoded) are not sent - the guest would refuse the request
        and the conversation would get no checkpoint: the checkpoint is taken without a count (`git_unsaved`, the note
        says the count was not possible); so is a repository whose tree the runner does not know (`gittree.Tip.known`,
        also for an older guest: `strip` then counts nothing). The other cause of no trees, the export asked again
        without them after a `413 size_exceeded` of the request with them, is `_export_with`'s; every cause, also a
        runner before `CONTEXT-NO-WORKSPACE`, is listed in 05-runner.md section 3.6. `exclude`: the hub's rule for a
        guest that applies it (`_exclude`), carried in the body. Last, whether the file modes of every repository are
        compared too (ADR-4681 section 8): the guest has `CONTEXT-MODE-BITS` or `CONTEXT-TREE-MODES` and the runner
        knows the executable files of each (`gittree.Tip.executable`); a session without a repository has none to
        compare. Only then is `git` an answer for the session's rest (`store.taken`, `_export`): a changed execute bit
        would stay unnoticed else. The first guest change takes one bit per path, the second the paths by name, which
        can double the request and is shorter only for few executable files: it is tried when the bits do not fit. When
        known modes fit in no form the guest takes, nothing is counted, as above: equal contents would hide a changed
        mode, and a switch of the VM would delete the only copy."""
        env = self.env
        async with env.sessions.transaction() as conn:
            tips = await gittree.tips(conn, sid, decoded=False)
            if not tips:
                tips = await self._readopt(conn, sid)
            await gittree.touch(conn, sid, tips)  # the rows this checkpoint names outlive `gittree.prune`
            counts = await guest_features.current_guest(conn, vm_id, guest_features.NO_WORKSPACE)
            bits = await guest_features.current_guest(conn, vm_id, guest_features.MODE_BITS)
            names = await guest_features.current_guest(conn, vm_id, guest_features.TREE_MODES)
        compares = bits or names
        executable = {tip.base.dir: packed for tip in tips if (packed := tip.executable) is not None}
        modes = not tips or (compares and len(executable) == len(tips))
        if not all(tip.known for tip in tips):
            # a commit whose tree the runner could not learn (`gittree.record_unknown`): nothing can be counted
            # against it, and counting its files as changed would name pushed work as lost
            env.line(f"checkpoint_uncounted session_id={sid} repos={len(tips)} reason=unknown")
            return tips, None, False, modes
        if not counts:
            return tips, None, True, modes
        build = functools.partial(
            offload.export_body,
            [(tip.base.dir, tip.packed, gitobj.object_format((tip.head or tip.base).commit)) for tip in tips],
            workspace_max_bytes=env.workspace_bytes,
            transcript_max_bytes=env.transcript_bytes,
            dirs_max=TREE_DIRS_MAX,
            files_max=TREE_FILES_MAX,
            exclude=exclude,
        )
        body = await build(executable=executable if compares else None, bits=bits)
        if body is not None and len(body) > TREE_REQUEST_BYTES and bits and names and executable:
            # one bit per path is more than the names of a tree with few executable files
            body = await build(executable=executable)
        if body is None:
            env.line(f"checkpoint_uncounted session_id={sid} repos={len(tips)} reason=count")
            return tips, None, False, modes
        if len(body) > TREE_REQUEST_BYTES:
            # long paths: the request would pass the guest's body limit and be refused `size_exceeded`
            env.line(f"checkpoint_uncounted session_id={sid} repos={len(tips)} reason=size")
            return tips, None, False, modes
        return tips, body, True, modes

    async def _readopt(self, conn: Any, sid: str) -> list[gittree.Tip]:
        """A session without `runner.git_tree` rows whose newest checkpoint named repositories (they should never be
        gone - `gittree.prune` keeps the rows of a session that has not ended -, but a lost reference would list the
        repository's files as lost without naming its branch): the references of that checkpoint
        (`context_session.checkpoint_refs`, its `git.json` v2) are adopted again, as a restore adopts them."""
        found = await store.checkpoint_references(conn, sid)
        if not found:
            return []
        try:
            references = gitpart.parse_references(json.dumps({"v": gitpart.GIT_VERSION, "repos": found}).encode())
        except ValueError:
            self.env.line(f"checkpoint_references_invalid session_id={sid}")
            return []
        await gittree.adopt_references(
            conn, sid, [(item.dir, item.repo, item.branch, item.commit, item.head) for item in references]
        )
        self.env.line(f"checkpoint_references_adopted session_id={sid} repos={len(references)}")
        return await gittree.tips(conn, sid, decoded=False)

    async def _watch_turn(self, session: records.LocalSession, vm: Any, found: archive.Context) -> None:
        """A `working` session whose conversation ends with a final answer and did not change since its export before
        (`ContextEnv.conversations`: the conversation file alone, so a workspace that changes does not hide it) may
        wait for input while it counts as working: its guest is asked (`_missed_end`). A session that does not work
        is forgotten here; after a restart of the daemon the first export only records the hash."""
        conversations = self.env.conversations
        if session.state != WORKING:
            conversations.pop(session.id, None)
            return
        before = conversations.get(session.id)
        conversations[session.id] = found.conversation_sha256
        if found.turn_ended and before == found.conversation_sha256:
            await self._missed_end(session.id, vm)

    async def _missed_end(self, sid: str, vm: Any) -> None:
        """The session counts as `working`, but its conversation ended with a final answer and has not changed since
        its export before: the end of its turn may never have arrived (2026-12-03: three resumed sessions stood
        `working` for hours, their agents idle at the input, their instructions waiting). The guest decides
        (`end_turn`, module docstring): it ends the turn and journals `idle` only when the session waits for input
        there; `state_conflict` means it does not (`turn_end_refused`). A guest without the action (an older golden,
        `guest_features.END_TURN`) is not asked. Nothing changes here: the guest's `idle` comes through the journal
        with every observer of an end of a turn."""
        env = self.env
        async with env.sessions.transaction() as conn:
            if not await guest_features.current_guest(conn, vm.id, guest_features.END_TURN):
                return
        try:
            async with await env.sessions.client(vm) as guest:
                await guest.control(sid, END_TURN)
        except GuestRefused as refused:
            outcome = "refused" if refused.error == "state_conflict" else "failed"
            env.line(f"turn_end_{outcome} session_id={sid} error={refused.error}")
            return
        except (GuestError, RunnerError) as exc:
            env.line(f"turn_end_failed session_id={sid} code={exc.code}")
            return
        env.line(f"turn_end_missed session_id={sid}")

    async def _export_with(
        self,
        due: DueSession,
        vm: Any,
        tar: Path,
        folder_key: str | None,
        *,
        body: bytes | None,
        repos: int,
        exclude: Mapping[str, Any] | None = None,
        modes: bool = False,
    ) -> bool:
        """`_export` with the request `body` that carries the trees; False when the guest refused that request as too
        large and the export was asked again without them (`_TreesRefused`): never `impossible` for the trees - the
        checkpoint is taken without a count (`git_unsaved`). `exclude`: the hub's rule for a guest that applies it
        (`_exclude`; in `body` when there is one). `modes`: `_export`."""
        try:
            await self._export(due, vm, tar, folder_key, body, exclude=exclude, modes=modes)
        except _TreesRefused:
            self.env.line(f"checkpoint_uncounted session_id={due.session_id} repos={repos} reason=refused")
            await self._export(due, vm, tar, folder_key, None, exclude=exclude)
            return False
        return True

    async def _export(
        self,
        due: DueSession,
        vm: Any,
        tar: Path,
        folder_key: str | None = None,
        body: bytes | None = None,
        *,
        exclude: Mapping[str, Any] | None = None,
        modes: bool = False,
    ) -> None:
        """Stream the guest's archive of the session into `tar` (with the session folder's key, `folder_key`, and, for
        a guest with `CONTEXT-NO-WORKSPACE`, the request `body` with the repositories' trees, sent as these bytes);
        `_Stop` when the guest refuses or fails. `exclude` (a guest with `CHECKPOINT-EXCLUDE`, `_exclude`): the hub's
        rule of what the checkpoint leaves out, sent with a request without `body` (a `body` carries it itself).
        `modes` (`_trees`) False: a refusal that calls the workspace clean proves only its contents, so it is no answer
        for the rest (ADR-4681 section 8)."""
        env = self.env
        extra: dict[str, Any] = {"exclude": exclude} if body is None else {"body": body}
        try:
            async with bulkio.FileSink(tar) as out, await env.sessions.client(vm) as guest:
                await guest.export_context(
                    due.session_id,
                    out.write,
                    workspace_max_bytes=env.workspace_bytes,
                    transcript_max_bytes=env.transcript_bytes,
                    folder_key=folder_key,
                    **extra,
                )
        except GuestRefused as refused:
            workspace = WORKSPACE_CAUSES.get(refused.cause or "")
            if body is not None and refused.error == "size_exceeded" and workspace is None:
                # possibly the trees, not the transcript: asked again without them. A guest that counted the workspace
                # against them took them, so its refusal is of the transcript
                raise _TreesRefused from None
            why = f"export_refused error={refused.error} cause={refused.cause or 'unknown'}"
            if refused.error in RETRY_REFUSALS:
                raise _Stop(why, postpone=True) from None
            first = await self._first(due)
            answer = workspace if modes or workspace != "git" else None
            raise _ended(refused.error, why, nothing=NOTHING_REFUSALS, first=first, workspace=answer) from None
        except GuestError as failed:
            raise _Stop(f"export_failed error={failed.code}", postpone=True) from None

    def _seal(self, session: records.LocalSession, key: tuple[int, bytes], tar: Path) -> StoredObject:
        """Compress, seal and cache the archive (runs in a worker thread)."""

        def feed(emit: Callable[[int, bytes], None]) -> int:
            with sealfile.open_read(tar) as source:
                return archive.compress_chunks(source, emit)

        ids = {"org": session.org_id, "wg": session.wg_id, "task": session.task_id, "session": session.id}
        return self._new_object(ids, key, feed, ts=self.env.sessions.at(), at=self.env.now())

    def _seal_again(self, obj: StoredObject, old_key: bytes, key: tuple[int, bytes]) -> StoredObject | None:
        """The cached archive of `obj` as a new object (runs in a worker thread): the same content with the time of the
        checkpoint it is, sealed chunk by chunk under the current `key`. None when a chunk is gone or does not open."""
        env = self.env
        manifest = obj.manifest

        def feed(emit: Callable[[int, bytes], None]) -> int:
            k_ctx = crypto.context_key(old_key, b64u_decode(manifest["salt"], SALT_BYTES), obj.object_id)
            chunks = int(manifest["chunks"])
            for index in range(chunks):
                sealed = env.cache.read_chunk(obj.task_id, obj.object_id, index)
                if sealed is None:
                    raise _ChunkGone
                emit(index, crypto.open_chunk(k_ctx, obj.object_id, index, sealed))
            return chunks

        ids = {"org": obj.org_id, "wg": obj.wg_id, "task": obj.task_id, "session": obj.session_id}
        try:
            return self._new_object(ids, key, feed, ts=str(manifest["ts"]), at=obj.created_at)
        except (_ChunkGone, CryptoError):
            return None

    def _new_object(
        self,
        ids: Mapping[str, str],
        key: tuple[int, bytes],
        feed: Callable[[Callable[[int, bytes], None]], int],
        *,
        ts: str,
        at: datetime,
    ) -> StoredObject:
        """A new object of the compressed pieces `feed` hands on (it returns their number), sealed and cached, with its
        signed manifest. `ids`: `org`, `wg`, `task` and `session` of the manifest."""
        env = self.env
        epoch, workgroup_key = key
        object_id = uuid7()
        salt = os.urandom(SALT_BYTES)
        k_ctx = crypto.context_key(workgroup_key, salt, object_id)
        sealed = _Sealed()

        def emit(index: int, piece: bytes) -> None:
            chunk = crypto.seal_chunk(k_ctx, object_id, index, piece)
            env.cache.write_chunk(ids["task"], object_id, index, chunk)
            sealed.hashes.append(crypto.chunk_hash(chunk))
            sealed.size += len(chunk)

        try:
            chunks = feed(emit)
        except BaseException:
            env.cache.remove(object_id)
            raise
        manifest = crypto.check_manifest(
            {
                "v": crypto.VERSION,
                "object": object_id,
                **ids,
                "author": env.device_id,
                "epoch": epoch,
                "salt": b64u_encode(salt),
                "chunks": chunks,
                "size": sealed.size,
                "digest": crypto.digest_of_hashes(sealed.hashes),
                "ts": ts,
            }
        )
        return StoredObject(
            object_id=object_id,
            task_id=ids["task"],
            session_id=ids["session"],
            org_id=ids["org"],
            wg_id=ids["wg"],
            source="local",
            state="sealed",
            manifest=manifest,
            sig=crypto.sign_manifest(env.signing_key, manifest),
            bytes=sealed.size,
            uploaded=0,
            attempts=0,
            created_at=at,
        )

    async def _drop(
        self,
        due: DueSession,
        why: str,
        outcome: str = "dropped",
        reason: str | None = None,
        workspace: str | None = None,
    ) -> str:
        """End the request without a checkpoint (`store.drop_due`). For a subagent the hub learns in the same
        transaction that its final archive was not taken, and why (`final_archive.report`: `none`)."""
        async with self.env.sessions.transaction() as conn:
            await store.drop_due(
                conn,
                due.session_id,
                due_seq=due.due_seq,
                at=self.env.now(),
                outcome=outcome,
                reason=reason,
                workspace=workspace,
            )
            session = await records.get(conn, due.session_id)
            if session is not None and session.depth != 0:
                await final_archive.report(
                    self.env,
                    conn,
                    task_id=session.task_id,
                    session_id=session.id,
                    state=final_archive.NONE,
                    reason=why,
                )
        self.env.line(f"checkpoint_dropped session_id={due.session_id} {why} outcome={outcome}")
        return "dropped"

    async def _first(self, due: DueSession) -> bool:
        """Whether the session never had a checkpoint here (no archive hash and no cached object of it)."""
        if due.archive_sha256 is not None:
            return False
        async with self.env.sessions.transaction() as conn:
            return not await store.has_object(conn, due.session_id)

    async def _postpone(self, due: DueSession, why: str, *, counted: bool = True) -> str:
        """Try the request again after its backoff, or drop it when its attempts ran out; with `counted` False (nothing
        was tried: `_Stop.undecided`) it stays due for as long as it takes."""
        if counted and due.attempts + 1 >= MAX_ATTEMPTS:
            return await self._drop(due, f"{why} attempts={due.attempts + 1}")
        next_at = self.env.now() + timedelta(seconds=retry_delay(due.attempts))
        async with self.env.sessions.transaction() as conn:
            await store.postpone(conn, due.session_id, next_at=next_at, counted=counted)
        self.env.line(f"checkpoint_postponed session_id={due.session_id} {why}")
        return "postponed"

    async def _take_safely(self, item: DueSession, *, last: bool = False) -> str:
        try:
            return await self.take(item, last=last)
        except Exception as exc:
            self.env.line(f"checkpoint_error session_id={item.session_id} error={type(exc).__name__}")
            with contextlib.suppress(Exception):
                await self._postpone(item, "error")
            return "error"

    async def take_all(self, dues: list[DueSession], *, last: bool = False) -> list[str]:
        """Take the checkpoints, at most `EXPORTS_AT_ONCE` at the same time; their results in order (`last`: `take`)."""
        gate = asyncio.Semaphore(EXPORTS_AT_ONCE)

        async def one(item: DueSession) -> str:
            async with gate:
                return await self._take_safely(item, last=last)

        return list(await asyncio.gather(*(one(item) for item in dues)))

    # -- before a VM goes away -----------------------------------------------------------------------------------

    async def flush_vm(self, vm_id: str) -> list[str]:
        """Take the checkpoints of the VM's main sessions now (before it is stopped, deleted or replaced; the caller
        bounds the time); returns their results. The uploads follow in the upload loop."""
        env = self.env
        async with env.sessions.transaction() as conn:
            await store.mark_vm_due(conn, vm_id, env.now())
            dues = await store.due_on_vm(conn, vm_id)
        results = await self.take_all(dues, last=True)
        env.line(f"vm_flushed vm_id={vm_id} checkpoints={len(dues)}")
        return results

    async def vm_pending(self, vm_id: str) -> bool:
        """Whether a checkpoint of a session on the VM that worked is still due (a stopped VM is then not replaced; a
        session that never worked has nothing to save, HOT-24)."""
        async with self.env.sessions.transaction() as conn:
            return bool(await store.due_on_vm(conn, vm_id, worked=True))

    # -- upload --------------------------------------------------------------------------------------------------

    async def upload(self, obj: StoredObject) -> str:
        """`committed`, `retry`, `refused` or `expired` (see the module docstring); a checkpoint above the limit a
        refusal of the same session named before is not sent (`ContextEnv.object_limits`). A log an older runner sealed
        is never sent: the hub stores no full log (ADR-080, addendum of 2026-12-12); it ends `refused` and leaves the
        cache."""
        if obj.kind != "context":
            return await self._finish(obj, "refused", f"upload_skipped code=log_not_kept kind={obj.kind}")
        limit = self.env.object_limits.get(obj.session_id)
        if limit is not None and obj.bytes > limit:
            return await self._finish(
                obj, "refused", f"upload_skipped code=quota_exceeded bytes={obj.bytes} limit={limit}"
            )
        return await self._send(obj)

    async def _send(self, obj: StoredObject) -> str:
        """Send the chunks the hub has not confirmed and the commit (`upload`)."""
        env = self.env
        oid = obj.object_id
        chunks = int(obj.manifest["chunks"])
        declared = declares_size(env.sessions.desired)
        commit = False
        try:
            for index in range(obj.uploaded, chunks):
                data = await bulkio.run(env.cache.read_chunk, obj.task_id, oid, index)
                if data is None:
                    return await self._finish(obj, "refused", "upload_refused code=chunk_missing")
                body: dict[str, object] = {"session_id": obj.session_id, "ct": b64u_encode(data)}
                if declared:
                    body["size"] = int(obj.manifest["size"])
                await env.hub.request("PUT", f"/v1/device/contexts/{oid}/chunks/{index}", body)
                async with env.sessions.transaction() as conn:
                    await store.uploaded(conn, oid, index + 1)
            commit = True
            await env.hub.request(
                "POST", f"/v1/device/contexts/{oid}/commit", {"manifest": obj.manifest, "sig": obj.sig}
            )
        except HubTransportError as failed:
            return await self._retry(obj, failed.describe())
        except HubRefusal as refused:
            if refused.code in UPLOAD_RETRY_CODES:
                return await self._retry(obj, f"code={refused.code}")
            async with env.sessions.transaction() as conn:
                current = await store.get_object(conn, oid)
            started = (current.uploaded if current is not None else obj.uploaded) > 0
            if _expired(refused, commit=commit, started=started):
                return await self._expired(obj, refused.code)
            learned = _object_limit(refused)
            if learned is not None:
                env.object_limits[obj.session_id] = learned
            return await self._finish(obj, "refused", f"upload_refused code={refused.code}")
        return await self._finish(obj, "committed", "checkpoint_committed")

    async def _expired(self, obj: StoredObject, code: str) -> str:
        """The hub dropped the interrupted upload: the object stays local, the session's checkpoint is due again. A
        session that is exported no more (`store.sent_again`) sends the cached archive as a new object instead: without
        it the hub would never get that checkpoint."""
        env = self.env
        again = await self._again(obj)
        async with env.sessions.transaction() as conn:
            await store.finish_object(conn, obj.object_id, "refused", env.now())
            if again is not None:
                await store.insert_object(
                    conn,
                    manifest=again.manifest,
                    sig=again.sig,
                    source="local",
                    state="sealed",
                    size=again.bytes,
                    at=again.created_at,
                    child=obj.child,
                )
            if not obj.child:
                await store.mark_due(
                    conn,
                    session_id=obj.session_id,
                    task_id=obj.task_id,
                    org_id=obj.org_id,
                    wg_id=obj.wg_id,
                    at=env.now(),
                    forget=True,
                )
            elif again is None:
                # a subagent ended and its guest let it go: no new export exists, the cached archive could not be
                # sealed again (a chunk or a key is gone) and stays as it is
                await self._refused(conn, obj, f"upload_expired code={code}")
        env.wake.set()
        if again is not None:
            env.upload_wake.set()
            env.line(f"upload_again object_id={again.object_id} before={obj.object_id} session_id={obj.session_id}")
        env.line(f"upload_expired code={code} object_id={obj.object_id} session_id={obj.session_id}")
        return "expired"

    async def _again(self, obj: StoredObject) -> StoredObject | None:
        """The cached archive of `obj` as a new object (`_seal_again`) when it goes up again as it is
        (`store.sent_again`), else None."""
        env = self.env
        async with env.sessions.transaction() as conn:
            if not await store.sent_again(conn, obj):
                return None
            key = await current_key(conn, env.sessions.storage_key, obj.wg_id)
            old = await load_scope_key(conn, env.sessions.storage_key, "wg", obj.wg_id, int(obj.manifest["epoch"]))
        if key is None or old is None:
            return None
        return await bulkio.run(self._seal_again, obj, old, key)

    async def _finish(self, obj: StoredObject, state: str, line: str) -> str:
        async with self.env.sessions.transaction() as conn:
            await store.finish_object(conn, obj.object_id, state, self.env.now())
            if state == "refused" and obj.child:
                await self._refused(conn, obj, line)
        self.env.line(f"{line} object_id={obj.object_id} session_id={obj.session_id}")
        return state

    async def _refused(self, conn: AsyncConnection[Any], obj: StoredObject, why: str) -> None:
        """The hub will not take the sealed final archive of a subagent: it learns so with the object's end
        (`final_archive.report`: `refused`, with the words of the log line `why`); the sealed copy stays in the
        cache."""
        await final_archive.report(
            self.env,
            conn,
            task_id=obj.task_id,
            session_id=obj.session_id,
            state=final_archive.REFUSED,
            reason=why,
            object_id=obj.object_id,
        )

    async def _retry(self, obj: StoredObject, why: str) -> str:
        next_at = self.env.now() + timedelta(seconds=retry_delay(obj.attempts))
        async with self.env.sessions.transaction() as conn:
            await store.retry_upload(conn, obj.object_id, next_at)
        self.env.line(f"upload_retry object_id={obj.object_id} {why}")
        return "retry"

    async def upload_round(self) -> int:
        """Upload every pending object whose backoff passed; returns their number. Before each archive of a subagent the
        queue is read again: a main session's checkpoint sealed since the round began goes first, so it waits for at
        most the one archive that is being sent."""
        sent: set[str] = set()
        for obj in await self._pending():
            if obj.child:
                for main in await self._pending():
                    if not main.child and main.object_id not in sent:
                        sent.add(main.object_id)
                        await self.upload(main)
            if obj.object_id not in sent:
                sent.add(obj.object_id)
                await self.upload(obj)
        if sent:
            await self.evict()
        return len(sent)

    async def _pending(self) -> list[StoredObject]:
        """The objects to send now, main sessions' checkpoints first (`store.uploads`)."""
        env = self.env
        async with env.sessions.transaction() as conn:
            return await store.uploads(conn, env.now())

    # -- cache ---------------------------------------------------------------------------------------------------

    async def evict(self) -> list[str]:
        """Remove cached objects (see the module docstring); returns their IDs."""
        env = self.env
        async with env.sessions.transaction() as conn:
            rows = await store.cache_rows(conn)
        newest: set[str] = set()
        seen: set[str] = set()
        removed: list[str] = []
        kept: list[StoredObject] = []
        for row in rows:  # newest first
            if row.kind == "log":  # a log leaves the cache once the hub holds it or refused it for good
                if row.state != "sealed":
                    removed.append(row.object_id)
                else:
                    newest.add(row.object_id)  # never evicted before the hub has it
                    kept.append(row)
                continue
            owner = f"session:{row.session_id}" if row.child else row.task_id  # kept per conversation, not per task
            first = owner not in seen
            seen.add(owner)
            if row.child and row.state == "committed":
                # the hub holds the subagent's archive and nothing continues from it here; an older one of the same
                # subagent is superseded by it
                removed.append(row.object_id)
                continue
            if first:
                newest.add(row.object_id)
            elif row.state != "sealed":
                removed.append(row.object_id)
                continue
            kept.append(row)
        total = sum(row.bytes for row in kept)
        for row in reversed(kept):  # oldest first
            if total <= env.cache_bytes:
                break
            if row.object_id in newest:
                continue
            removed.append(row.object_id)
            total -= row.bytes
        if total > env.cache_bytes:
            env.line(f"cache_full bytes={total} limit={env.cache_bytes}")
        await bulkio.run(env.blobs.evict)
        for object_id in removed:
            async with env.sessions.transaction() as conn:
                await store.delete_object(conn, object_id)
            await bulkio.run(env.cache.remove, object_id)
        return removed

    # -- loop ----------------------------------------------------------------------------------------------------

    async def round(self) -> int:
        """One export pass: periodic dues and the ends no guest reported (`store.mark_ended`), then the due checkpoints.
        Returns their number."""
        env = self.env
        async with env.sessions.transaction() as conn:
            await store.mark_periodic(conn, interval_s=env.interval_s, at=env.now())
            await store.mark_ended(conn, at=env.now())
            dues = await store.due(conn, env.now())
        await self.take_all(dues)
        if dues:
            await self.evict()
        return len(dues)
