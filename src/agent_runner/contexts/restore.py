"""Restore of the original conversation into a new sandbox, and the reported emergency path (ADR-072 section 7;
decisions/KOR-33.md, review KOR-33 nos. 1, 3, 6, 10, 16-18, 20 and 22). Replaces the `restart_hint` of RUN-05
(decisions/RUN-05.md no. 20).

`amend(session, request)` is the request amender of every main-session start (and of a resume whose VM changed,
`prompts.resume.Resumer`):

1. **The final checkpoint first** (review no. 1). The session continues a *source*: the hub's `resume_from` (the
   task's previous main session), or the session itself when it is resumed on another VM. When the source ran on
   this device, the restore waits - polling every `LOCAL_STEP_S`, at most `ContextEnv.wait_s` (180 s) - until the
   source has reached a settled state (`idle`, `suspended`, `stopped`, `failed`; for the session itself any state)
   and none of its checkpoints is due any more (taken, identical or given up), or until its VM no longer runs; a
   sealed local object is enough, the upload is not awaited. When the source ran on another device, the restore
   reads `GET /v1/device/state` every `HUB_STEP_S` until the hub names a checkpoint of the source (`context`),
   at most `wait_s`. Either way it then continues with the newest checkpoint it has; when the wait ran out it is
   `stale`, which the harness sentence and the audit say. **After a device failure** (ADR-087 section 3.5) the
   desired state names the session in `failovers {session_id, from_session, cancelled_runs}`: when `from_session` is
   the source, nothing is waited for (the failed device never sends that final checkpoint) and the hub's `context`
   (the checkpoint it pinned at the move) and the local cache are ordered as below. A malformed `failovers` entry is
   ignored (the restore then waits as for any source of another device). An entry with `cut` (ADR-631 section 6
   step 4: the source's waiting turn was cut for a move and its device ended it as at every end) still waits for the
   final checkpoint, and its sentence says that the turn's instruction is repeated.
2. **Which checkpoint** (review nos. 6, 10): every cached object of the task (refused ones too: their local copy is
   complete) and the hub's `context {object_id, session_id, created_at, size}`, ordered like the hub orders them
   (`agent_hub.contexts.store`): the session first - the session itself, then the source, then the others by the
   creation time of their session (known for this device's sessions; for another device's session the object's own
   time stands in) -, within a session the newest object (UUIDv7). Without any, a session that continues earlier
   work of the task (`resume_from`, earlier prompts of the task, a resume) takes the emergency path with
   `context_missing`; a first session starts as before.
3. `fetch_verified`: manifest and chunks from the cache, else from the hub (`GET /v1/device/contexts/{object}` and
   `.../chunks/{i}`). A hub read that fails for a transient reason (transport, `unavailable`, `rate_limited`) is
   retried with backoff (`FETCH_BACKOFF_S`, doubling, at most `FETCH_BACKOFF_CAP_S`) until `wait_s` from the start
   of the restore; `not_found` or any other refusal ends it at once (review no. 3; the residual risk - a hub outage
   longer than `wait_s` starts the session fresh, and its later checkpoints supersede the old context - is
   documented in decisions/KOR-33.md). Checks of ADR-072 section 3: the signature with the author device's key from
   the verified membership log - the author must have been a device assigned to the workgroup at the manifest's
   epoch (a log state of that epoch, review no. 17) -, `object`/`org`/`wg`/`task` equal the restoring session's,
   chunk count, total size and digest, every chunk opens (AEAD) with `k_ctx` of the manifest's epoch key; the gzip
   stream decompresses within `archive.archive_bytes` into a 0700 scratch file, passes `archive.inspect` and its
   `context.json` names the task and the manifest's session. Decryption and decompression run in the threads of
   `bulkio` (as every file step of a restore, HOT-49), the archive check in a worker process (`offload`, HOT-40). A
   cached checkpoint that fails these checks is read again from the hub when the hub holds it (review no. 18). A
   checkpoint whose restore made the start fail on this device (`agent_start_failed` or `sandbox_failed` before the
   restored agent ran, marked by `sessions.events.fail` - also when the guest refused the request itself) is not used
   by the next start of the task, and never again after `store.RESTORE_FAILURES_MAX` such failures
   (`store.restore_refused`, log `restore_skipped`): that start takes the reported emergency path (`restore_failed`),
   with the workspace from the task's branch and its messages (`RESTORE_FAILED_LINE`, also for the other
   `restore_failed` cases), and the task shows the one sentence of the web's `resume.reason.restore_failed`. The hub
   keeps the same rule for every device (`agent_hub.contexts.start_failures`): a desired entry that names
   `context_refused` takes that emergency path at once, without waiting for a final checkpoint and without a
   checkpoint the hub holds or an older one (`refused_object`) - unless the cache holds a checkpoint of the session
   itself or of its source that the hub does not hold (upload pending or refused) and, when this device has the
   refused one as well, that is newer than it: that one is restored.
4. `compatible`: `agent_kind` must be the restoring session's program (its request's `agent_program`, absent: Claude
   Code; the second program `codex-app-server` since the owner's decision of 2026-12-14, ADR-1027) and, for Claude
   Code, the target VM's Claude Code at least the highest `version` of the transcript lines (spike KOR-33).
5. **The code comes back from git** (ADR-072 addendum 2026-12-12: the hub stores no copies of code): a checkpoint
   holds no workspace, so the restored workspace starts empty. The note names, for every repository of `git.json` v2
   (`archive.Context.references`), the `github.checkout` to make - its branch (the commit it held at the checkpoint
   for comparison), else its commit -, an unpushed commit to `github.push` first, and what git did not hold and is
   lost (`unsaved_text`: counts and paths, or that it could not be counted). The session makes the checkout itself,
   through the platform's operation: the runner holds no credential (rule E-62, ADR-538), and `github.checkout`
   resolves the task's GitHub identity, checks the rights and records the result like every checkout. The restored
   session gets the references as its own (`gittree.adopt_references`), so its next checkpoint names them again; the
   archive the guest stages leaves `git.json` out (`gitpart.unreferenced`: the guest's stage takes only `context.json`,
   `transcript/` and `work/`). A
   checkpoint sealed before (`git.json` v1) is expanded as before (`gitpart.expand`): the committed files of each named
   repository come from the device's encrypted copies; a repository with a copy the device does not hold or cannot
   read is left `pending` - the archive's changes go to `restore-pending/<dir>/`, the note names the commit to check
   out, and the workspace counts as `partial`; it never fails the restore. The note also names the rebuildable
   directories such a checkpoint left out, and the bundles of `github.bundle` it left out (`archive.Context.bundles`).
   Such a restored session gets the complete repositories as its git bases (`gittree.adopt`).
6. `POST /v1/contexts/{session}/stage` to the session's VM (its own timeout: the guest reads the whole transcript there,
   not in the create, review no. 9), then the request gets `restore {claude_session_id, object_id, note}`: `note` is the
   one sentence about what changed (`restored_line`: same VM, another VM of this device, the new version of a VM
   switched to a newer golden (ADR-093) or a VM of another device - review no. 22 -, the checkpoint time, the workspace
   state and what was left out, `stale`, the work VM; after a device failure the failover sentence: the device it ran on
   failed (or, on the same device, it was restarted following a failure), work after the checkpoint may be lost and the
   interrupted instruction is repeated, how many test runs were cancelled there). It is not put into the harness
   context: Claude Code keeps the system prompt of a conversation in its transcript and ignores
   `--append-system-prompt-file` on `--resume`, so a resumed model never reads the harness file. The guest attaches the
   note with the current session facts once to the first hook answer of the resumed conversation
   (`agent_guest.hook_addons.notice`). The audit `session.context_restored {object_id, workspace, stale, moved?,
   unsaved?}` (`workspace` = `git` or `git_unsaved` with `unsaved`, the number of files git did not hold, for a hub
   with `contexts.api` 2 - an older hub gets `full` or `partial` -, and `full`, `partial`, `omitted` or `empty` for a
   checkpoint sealed before; `moved: "golden"` after a switch of the session's VM to a
   newer golden, ADR-093 section 4) is only recorded here and sent by the state observer once the guest reports
   `agent_starting` (review no. 16). A fetched checkpoint stays in the cache (`fetched`).

Any failure takes the emergency path (`fallback`): the earlier `RESTART_LINE` (read the task's messages) and the audit
row `session.context_fallback {reason}` - `context_missing`, `context_invalid`, `context_unavailable` (hub or cache
not reachable, key of the epoch missing), `version_incompatible`, `restore_failed` (the guest refused the stage or an
earlier start from this checkpoint failed), `model_family_changed` (the hub's `context_refused` names the reason
`model_family`: the checkpoint's session was served across provider families, ADR-791 - the session starts a new
conversation at once, `MODEL_FAMILY_LINE`; the same for a cached checkpoint of a session this device ended for that
reason, `store.crossed`, or of one from before the binding whose model belongs to the other family than its access,
whatever the hub offered, and for a conversation of the other family than the one the session is bound to,
`_refuse`), `context_overflow` (the hub's `context_refused` names the reason `context_overflow`, ADR-064 section 1a;
and on either path, whatever the hub offered or refused, no checkpoint of a session the entry names in
`overflowed_sessions` - the task's sessions whose conversation no longer fit the model's context window - is restored,
cached ones included, and no final checkpoint of such a source is waited for: when only such checkpoints were there,
the session starts a new conversation, `CONTEXT_OVERFLOW_LINE`). Never silent.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from agent_runner import bulkio, sealfile
from agent_runner.contexts import archive, gitpart, gittree, offload, store
from agent_runner.contexts.env import ContextEnv, audit_body
from agent_runner.contexts.store import StoredObject
from agent_runner.crypto import context as crypto
from agent_runner.crypto.encoding import b64u_decode, parse_time
from agent_runner.crypto.errors import CryptoError
from agent_runner.crypto.kdf import SALT_BYTES
from agent_runner.guestlink.errors import GuestError
from agent_runner.model.access import FAMILY_OF, foreign
from agent_runner.orgs.keys import load_scope_key
from agent_runner.prompts.resume import RESTART_LINE, listed, restarted
from agent_runner.reconcile import wire
from agent_runner.sessions import records
from agent_runner.sessions.desired import FAMILIES
from agent_runner.sessions.failover import Failover, failover_of
from agent_runner.sessions.records import LocalSession
from agent_runner.sync.http import HubRefusal, HubTransportError
from agent_runner.taskwipe import folders
from agent_runner.vm import records as vm_records

FETCH_BACKOFF_S = 1.0
FETCH_BACKOFF_CAP_S = 15.0
LOCAL_STEP_S = 1.0
HUB_STEP_S = 5.0
READ_BYTES = 1024 * 1024
TRANSIENT_CODES = frozenset({"unavailable", "rate_limited"})
SETTLED_STATES = frozenset({"idle", "suspended", "stopped", "failed"})
FAILED_START_REASONS = store.START_FAILURES
STARTED_STATES = frozenset({"working", "idle", "suspended"})
RESTORED = "session.context_restored"
FALLBACK = "session.context_fallback"
STATE_TARGET = "/v1/device/state"
REASONS = frozenset(
    {
        "context_missing",
        "context_invalid",
        "context_unavailable",
        "version_incompatible",
        "restore_failed",
        "model_family_changed",
        "context_overflow",
    }
)
CONTEXT_OVERFLOW = "context_overflow"
"""`context_refused.reason` and the fallback reason (ADR-064 section 1a): the checkpoint's session failed because its
conversation no longer fit the model's context window, so the session starts a new conversation at once."""
FROM_THE_TASK = (
    "\n  Your workspace is empty: go on from the task's branch or pull request, if any (`github.checkout`), and its"
    " messages."
)
"""The second line of each emergency path's line below: where the session goes on."""
CONTEXT_OVERFLOW_LINE = (
    "- The earlier conversation outgrew the context window, so this session starts a new one: keep your context short."
    + FROM_THE_TASK
)
"""The harness line of the emergency path `context_overflow`, after `RESTART_LINE`."""
MODEL_FAMILY = "model_family"
"""`context_refused.reason` (ADR-791): the checkpoint belongs to a session that was served across provider families."""
MODEL_FAMILY_CHANGED = "model_family_changed"
"""The fallback reason of a session that starts without such a checkpoint, nor any cached one of its source."""
REFUSED_FALLBACK = {MODEL_FAMILY: MODEL_FAMILY_CHANGED, CONTEXT_OVERFLOW: CONTEXT_OVERFLOW}
"""The fallback reason of a session whose checkpoint the hub refused with a `context_refused.reason`; without one (a
failed start) it is `restore_failed`."""
MODEL_FAMILY_LINE = (
    "- The earlier conversation belongs to another provider family, so this session starts a new one on its own model."
    + FROM_THE_TASK
)
"""The harness line of the emergency path `model_family_changed`, after `RESTART_LINE`."""
OMITTED_KINDS = "protected names such as .git or AGENTS.md, links leaving the workspace, special or unreadable files"
UNREAD_KINDS = "special files, files of another owner, unreadable files or directories"
"""What `gitpart.Unsaved.unread` counts: entries the checkpoint's walk could not read - unsaved, never silent."""
GIT_TEXT = (
    "your workspace starts empty, because the platform stores no copies of code - git holds it (bundles of"
    " github.bundle must be requested again too)"
)
"""`workspace_text` of a checkpoint without workspace (ADR-072 addendum 2026-12-12); `references_text` follows."""
GIT_STATES_FOR_OLDER_HUB = {"git": "full", "git_unsaved": "partial"}
"""The audit `workspace` an older hub knows (without `contexts.api` 2) for the states of a checkpoint without
workspace: `full` - git holds all of it -, `partial` - work git did not hold is lost."""
GIT_API = 2
"""The `contexts.api` of the desired state from which a hub knows `git`, `git_unsaved` and `unsaved` in the audit
`session.context_restored` (`agent_hub.contexts.device_state`)."""
STALE_TEXT = (
    " The final checkpoint of the session before was not available in time: its last steps may be missing from this"
    " conversation and from the workspace."
)
_EARLIEST = datetime.min.replace(tzinfo=UTC)
WORK_VM_TEXT = " A work VM you used before does not exist any more: request a new one when you need it."
NOTE_MAX = 4096
"""The longest `restore.note` the guest accepts (`contracts/guest/sessions-create.request.json`)."""
RESTORE_FAILED_LINE = (
    "- The saved state of the earlier session could not be used, so this session starts without it." + FROM_THE_TASK
)
"""The harness line of the emergency path `restore_failed`, after `RESTART_LINE`."""


class RestoreFailed(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class Ref:
    """The hub's newest committed checkpoint of the task (desired entry `context`)."""

    object_id: str
    created_at: str
    session_id: str | None = None
    family: str | None = None
    """The provider family of the checkpoint's conversation (ADR-791), None when the hub does not know or name it."""


@dataclass(frozen=True)
class Restored:
    object_id: str
    context: archive.Context
    manifest: Mapping[str, Any]
    pending: tuple[gitpart.Pending, ...] = ()
    """Repositories whose committed files this device does not hold (`gitpart.expand`)."""
    dropped: tuple[str, ...] = ()
    """Rebuildable directories the checkpoint left out (`gitpart.REBUILDABLE`), workspace paths."""

    @property
    def workspace_state(self) -> str:
        return "partial" if self.pending else self.context.workspace_state


def references_text(context: archive.Context) -> str:
    """For a checkpoint without workspace (ADR-072 addendum 2026-12-12): each repository to check out from git - its
    branch, else its commit -, an unpushed commit to push first, and what git did not hold (`gitpart.Unsaved`)."""
    if context.workspace != gitpart.WORKSPACE_NONE:
        return ""
    if context.references:
        named = "; ".join(_reference_text(item) for item in context.references)
        text = f" Check out your code from git before you continue: {named}."
    else:
        text = " The session had checked out no repository through the platform."
    return text + unsaved_text(context.unsaved)


def _reference_text(item: gitpart.Reference) -> str:
    """One repository of the note: the checkout to make, after the push of an unpushed commit."""
    if item.head is not None and item.head == item.commit:
        return (
            f"{item.dir}: first github.push of {item.head} to a branch - this task made that commit but never pushed"
            f" it, GitHub keeps it only for a while -, then github.checkout of {item.repo} ref that branch"
        )
    if item.head is not None:
        branch = item.branch or "its branch"
        return (
            f"{item.dir}: first github.push of {item.head} to {branch} - you made that commit with github.commit but"
            f" never pushed it, GitHub keeps it only for a while -, then github.checkout of {item.repo} ref {branch}"
            f" (the last pushed commit was {item.commit})"
        )
    if item.branch is None:
        return f"{item.dir}: github.checkout of {item.repo} at {item.commit}"
    return f"{item.dir}: github.checkout of {item.repo} ref {item.branch} (it held {item.commit} at the checkpoint)"


def unsaved_text(unsaved: gitpart.Unsaved | None) -> str:
    """What of the workspace git did not hold and is lost with the old workspace (empty: git held all of it)."""
    if unsaved is None:
        return (
            " Whether your workspace had changes git did not hold could not be counted; anything you had not committed"
            " and pushed is lost."
        )
    if unsaved.files == 0:
        return " Git held all of your work at the checkpoint."
    counts = [
        f"{number} {one if number == 1 else many}"
        for number, one, many in (
            (unsaved.changed, "changed or new file in repositories", "changed or new files in repositories"),
            (unsaved.deleted, "deleted file in repositories", "deleted files in repositories"),
            (unsaved.outside, "file outside repositories", "files outside repositories"),
            (
                unsaved.unread,
                f"entry that could not be read ({UNREAD_KINDS})",
                f"entries that could not be read ({UNREAD_KINDS})",
            ),
        )
        if number
    ]
    more = unsaved.files - len(unsaved.paths)
    names = ", ".join(unsaved.paths)
    listed_paths = "" if not names else f" - {names}" + (f" and {more} more" if more > 0 else "")
    return (
        f" Lost because git did not hold them (never committed and pushed): {', '.join(counts)}{listed_paths}; redo"
        " what you still need."
    )


def pending_text(restored: Restored) -> str:
    """What the session must fetch from git or build again itself (empty when nothing)."""
    text = references_text(restored.context)
    if restored.pending:
        named = "; ".join(
            f"{item.dir}: github.checkout of {item.repo} at {item.commit}"
            + (f" (branch {item.branch})" if item.branch else "")
            + f", then move your changes from {gitpart.PENDING}/{item.dir} over it"
            for item in restored.pending
        )
        text += (
            " The committed files of these repositories are not on this device and were not restored, only your"
            f" changes to them (paths you had deleted are listed in {gitpart.PENDING}/<dir>.deleted): {named}."
        )
    if restored.context.bundles:
        text += (
            " The checkpoint did not keep these git bundles; request github.bundle again before you clone one: "
            + ", ".join(f"{folder}/{gitpart.BUNDLE_FILE}" for folder in restored.context.bundles)
            + "."
        )
    if restored.dropped:
        text += (
            " These dependency and cache directories were not kept and must be installed or built again: "
            + ", ".join(restored.dropped)
            + "."
        )
    return text


def references_file_text(context: archive.Context) -> str:
    """The text of `gitpart.REFERENCES_FILE` in the restored workspace: every repository of the checkpoint with the
    checkout to make and the push to make first - references only, no content."""
    lines = [
        "Check out your code from git before you continue (written by the platform at the restore; references only).",
        "",
        *(f"- {_reference_text(item)}" for item in context.references),
    ]
    return "\n".join(lines) + "\n"


def _compact_reference(item: gitpart.Reference) -> str:
    """One repository in the short form of a long note: directory, repository, ref, and a push to make first."""
    ref = f"ref {item.branch}" if item.branch is not None else f"at {item.commit}"
    push = "" if item.head is None else f", first github.push of {item.head} to {item.branch or 'its branch'}"
    return f"{item.dir}: {item.repo} {ref}{push}"


def _counted(restored: Restored) -> str:
    """Bundles and rebuildable directories of a long note, by their count."""
    text = ""
    if restored.context.bundles:
        count = len(restored.context.bundles)
        text += f" The checkpoint did not keep {count} git bundles; request github.bundle again before you clone one."
    if restored.dropped:
        count = len(restored.dropped)
        text += f" {count} dependency and cache directories were not kept and must be installed or built again."
    return text


def fit_note(line: str, restored: Restored, max_length: int = NOTE_MAX) -> str:
    """`line` and `pending_text`, at most `max_length` characters (`restore.note` of the guest's request contract).
    Without the bound a workspace with many repositories or directories made a note the guest refuses
    (`400 request_invalid` at `/restore/note`), and every start from that checkpoint failed. A longer note keeps every
    statement true and complete: fewer unsaved paths (their counts stay), then - for a checkpoint without workspace -
    the loss first and every repository in a short form, then the loss and the name of `gitpart.REFERENCES_FILE`,
    which the restore wrote into the workspace with every repository (`references_file_text`); bundles and rebuildable
    directories by their count. Only a checkpoint sealed before 2026-12-12 with repositories left pending points to
    `restore-pending/`, which its expansion wrote."""
    note = line + pending_text(restored)
    if len(note) <= max_length:
        return note
    unsaved = restored.context.unsaved
    if unsaved is not None and unsaved.paths:
        for keep in (10, 0):
            fewer = replace(restored.context, unsaved=replace(unsaved, paths=unsaved.paths[:keep]))
            note = line + pending_text(replace(restored, context=fewer))
            if len(note) <= max_length:
                return note
        restored = replace(restored, context=fewer)
    context = restored.context
    if context.workspace == gitpart.WORKSPACE_NONE and context.references:
        loss = unsaved_text(context.unsaved)
        listed = "; ".join(_compact_reference(item) for item in context.references)
        note = f"{line}{loss} Check out your code from git before you continue (github.checkout): {listed}."
        note += _counted(restored)
        if len(note) <= max_length:
            return note
        if context.referenced:
            note = (
                f"{line}{loss} Check out your code from git before you continue: {gitpart.REFERENCES_FILE} in your"
                f" workspace lists all {len(context.references)} repositories with the branch or commit to check out"
                " and the pushes to make first; read it now."
            )
            note += _counted(restored)
            if len(note) <= max_length:
                return note
    note = line + pending_text(replace(restored, context=replace(context, bundles=()), dropped=())) + _counted(restored)
    if len(note) <= max_length:
        return note
    if restored.pending:
        tail = f" ... (cut; see {gitpart.PENDING}/ for every repository that was not restored)."
    else:
        tail = " ... (the rest of this note was cut)."
    return note[: max(0, max_length - len(tail))].rstrip() + tail


def knows_git_states(desired: Mapping[str, Any] | None) -> bool:
    """Whether the hub names `contexts.api` of at least `GIT_API` in its desired state (module docstring)."""
    found = None if desired is None else desired.get("contexts")
    api = found.get("api") if isinstance(found, Mapping) else None
    return isinstance(api, int) and not isinstance(api, bool) and api >= GIT_API


def audit_detail(
    restored: Restored, *, object_id: str, stale: bool, desired: Mapping[str, Any] | None
) -> dict[str, Any]:
    """The detail of `session.context_restored`: `workspace` (for a hub without `GIT_API` a checkpoint without
    workspace is named `full` or `partial`, `GIT_STATES_FOR_OLDER_HUB`) and, for a hub with it, `unsaved` - the number
    of files git did not hold, None when it could not be counted."""
    state = restored.workspace_state
    detail: dict[str, Any] = {"object_id": object_id, "workspace": state, "stale": stale}
    if state not in archive.GIT_STATES:
        return detail
    if not knows_git_states(desired):
        detail["workspace"] = GIT_STATES_FOR_OLDER_HUB[state]
        return detail
    unsaved = restored.context.unsaved
    detail["unsaved"] = None if unsaved is None else unsaved.files
    return detail


@dataclass(frozen=True)
class Candidate:
    """A checkpoint the restore may use: its order key (see the module docstring) and the cached row, if any."""

    object_id: str
    key: tuple[int, datetime, str, str]
    cached: StoredObject | None


def parse_ref(value: object) -> Ref | None:
    """The desired entry's `context`; None when absent, `wire.ResponseInvalid` when malformed."""
    if value is None:
        return None
    data = wire.obj(value, "sessions")
    created = data.get("created_at")
    if not isinstance(created, str) or not 0 < len(created) <= 64:
        raise wire.ResponseInvalid("sessions")
    session = data.get("session_id")
    family = data.get("family")
    if family is not None and family not in FAMILIES:
        raise wire.ResponseInvalid("sessions")
    return Ref(
        object_id=wire.uuid_text(data.get("object_id"), "sessions"),
        created_at=created,
        session_id=None if session is None else wire.uuid_text(session, "sessions"),
        family=family,
    )


def _moment(text: object) -> datetime:
    try:
        return parse_time(str(text))
    except CryptoError:
        return _EARLIEST


def order_key(
    *, object_id: str, session_id: str | None, own: str, source: str | None, session_time: datetime
) -> tuple[int, datetime, str, str]:
    """The order of the module docstring: own session, source, then by session time; then by object ID."""
    rank = 2 if session_id == own else 1 if source is not None and session_id == source else 0
    return rank, session_time, session_id or "", object_id


def choose(candidates: list[Candidate]) -> Candidate | None:
    """The newest candidate (see the module docstring); a cached row wins over the hub's reference of the same
    object."""
    best: Candidate | None = None
    for item in candidates:
        if best is None or item.key > best.key or (item.key == best.key and item.cached is not None):
            best = item
    return best


def _program(request: dict[str, Any]) -> str | None:
    """The agent program a start request names (`agent_program`, left out for the first program: None)."""
    program = request.get("agent_program")
    return program if isinstance(program, str) else None


def compatible(context: archive.Context, target_version: str | None, program: str | None = None) -> bool:
    """The version rule (spike KOR-33, decisions/KOR-33.md): the agent kind of the restoring session's program
    (`program`, the request's `agent_program`; absent: the first program) - a checkpoint is never restored into a
    session of another program -, and for the first program the target VM's Claude Code is at least the highest
    version written into the transcript (an older one may not read newer entries; older and newer versions otherwise
    resume each other). An unknown target version or a transcript without versions does not block the restore. The
    second program's version is the one its golden attests (`agent_guest.codex_runtime.load_capability`): no rule of
    the transcript applies (ADR-1027, the owner's decision of 2026-12-14)."""
    if context.agent_kind != (program or archive.AGENT_KIND):
        return False
    if context.agent_kind != archive.AGENT_KIND:
        return True
    target = archive.version_key(target_version)
    return context.max_version is None or target is None or target >= context.max_version


def workspace_text(context: archive.Context) -> str:
    state = context.workspace_state
    if state == "partial":
        count = context.workspace_omitted
        noun = "entry" if count == 1 else "entries"
        return f"your workspace was restored, but {count} {noun} of it could not be saved ({OMITTED_KINDS})"
    return {
        "full": "your workspace was restored as it was",
        "omitted": "your workspace was too large to be saved and starts empty",
        "empty": "your workspace was empty",
        "git": GIT_TEXT,
        "git_unsaved": GIT_TEXT,
    }[state]


def cancelled_text(count: int) -> str:
    """The cancelled test runs of the failed device (empty when none)."""
    if count == 0:
        return ""
    if count == 1:
        return " 1 test run that was running there was cancelled: start it again when you need its result."
    return f" {count} test runs that were running there were cancelled: start them again when you need their results."


def restored_line(restored: Restored, *, where: str, stale: bool, failover: Failover | None = None) -> str:
    """The one sentence about what changed (`restore.note` of the create request); `where` is `same_vm`, `other_vm`,
    `golden` (the session's VM was switched to a newer golden, ADR-093) or `other_device`; `failover` gives the
    variant after a device failure (ADR-087 sections 3.5 and 3.7: another device, or this one after its restart;
    nothing was waited for, so it is never `stale`), which also names the other cause of such an entry, a runner below
    the minimum version (`agent_hub.failover.device_state`; the entry does not tell them apart); a failover with `cut`
    the variant after a turn cut for a move (ADR-631 section 6 step 4: its final checkpoint was waited for)."""
    if failover is not None and failover.cut:
        moved = (
            "on a VM of another device because the device it ran on had no room for its work VM"
            if where == "other_device"
            else "after its waiting turn was ended to move it to a device with room"
        )
        return (
            f"This is your own earlier conversation of this task, continued {moved}, from its checkpoint of"
            f" {restored.manifest['ts']}; {workspace_text(restored.context)}. Nothing ran in that turn outside this"
            f" platform: the instruction of that turn is repeated next.{STALE_TEXT if stale else ''}{WORK_VM_TEXT}"
        )
    if failover is not None:
        moved = (
            "on a VM of another device because the device it ran on failed or its runner was too old"
            if where == "other_device"
            else "on this device after it was restarted following a failure or its runner was updated"
        )
        return (
            f"This is your own earlier conversation of this task, continued {moved}, from its checkpoint of"
            f" {restored.manifest['ts']};"
            f" {workspace_text(restored.context)}. Work after that checkpoint may be lost: the interrupted instruction"
            f" is repeated next.{cancelled_text(failover.cancelled_runs)}{WORK_VM_TEXT}"
        )
    if where == "golden":
        # the VM was replaced by one of the newest golden while the session was paused (ADR-093 section 4); its work
        # VMs are separate and still there
        carried = "" if restored.context.workspace_state in archive.GIT_STATES else " your files were carried over:"
        return (
            "This is your own earlier conversation of this task, continued from its checkpoint of"
            f" {restored.manifest['ts']} on the new version of the workgroup VM (it was updated while the session was"
            f" paused);{carried} {workspace_text(restored.context)}.{STALE_TEXT if stale else ''}"
        )
    place = {
        "same_vm": "in a new sandbox on the same VM",
        "other_vm": "on another VM of this device",
        "other_device": "on a VM of another device",
    }[where]
    return (
        "This is your own earlier conversation of this task, continued from its checkpoint of"
        f" {restored.manifest['ts']} {place}; {workspace_text(restored.context)}.{WORK_VM_TEXT}"
        f"{STALE_TEXT if stale else ''}"
    )


class Restorer:
    def __init__(self, env: ContextEnv) -> None:
        self.env = env
        self.deadline = 0.0
        # the agent program of the restoring session (`agent_program` of its request, None: the first program)
        self.program: str | None = None

    # -- the amender ---------------------------------------------------------------------------------------------

    async def amend(self, session: LocalSession, request: dict[str, Any]) -> str | None:
        """Restore into the request or take the emergency path; returns `restored`, the fallback reason or None (a
        first session without checkpoint)."""
        if session.depth != 0:
            return None
        env = self.env
        self.deadline = env.clock() + env.wait_s
        self.program = _program(request)
        entry = listed(env.sessions, session.id)
        try:
            ref = parse_ref(None if entry is None else entry.get("context"))
            skipped = overflowed_sessions(entry)
        except wire.ResponseInvalid:
            return await self.fallback(session, request, "context_invalid")
        source = _source(session, entry)
        failover = failover_of(env.sessions.desired, session.id)
        if failover is not None and failover.from_session != source:
            failover = None
        refused = refused_object(entry)
        stale = overflowed = False
        if refused is not None:
            # the hub refused the checkpoint after a failed start from it (on any device): no wait, no checkpoint the
            # hub holds (it offered its newest, so every other one is older) and no older one - only a cached
            # checkpoint of this session or of its source the hub does not hold (upload pending or refused), newer
            # than the refused one when this device has that one as well. The same for a checkpoint whose conversation
            # crossed provider families (ADR-791); a cached one of a crossed session or of the other family is left
            # out by `_refuse` when it is chosen. No checkpoint of a session the entry names in `overflowed_sessions`
            # (its conversation no longer fit, ADR-064 section 1a), on either path
            reason = refused_reason(entry)
            why = reason or "start_failed_at_hub"
            env.line(f"restore_skipped session_id={session.id} object_id={refused} reason={why}")
            found = await self.candidates(session, source, None)
            floor = max((item.key for item in found if item.object_id == refused), default=None)
            chosen = choose(
                [
                    item
                    for item in found
                    if item.cached is not None
                    and item.cached.state != "committed"
                    and item.cached.session_id in (session.id, source)
                    and item.cached.session_id not in skipped
                    and (floor is None or item.key > floor)
                ]
            )
            if chosen is None:
                return await self.fallback(session, request, REFUSED_FALLBACK.get(reason or "", "restore_failed"))
            ref = None
        else:
            # a failed device uploads no final checkpoint; a session whose turn was cut for a move does (ADR-631); an
            # overflowed source's final checkpoint holds the too-long conversation: no wait for it
            if source is not None and source not in skipped and (failover is None or failover.cut):
                ref, stale = await self.wait_final(session, source, ref)
            found = await self.candidates(session, source, ref)
            kept = [item for item in found if _session_of(item, ref) not in skipped]
            chosen = choose(kept)
            overflowed = len(kept) < len(found)
        if chosen is None:
            if overflowed:
                # only checkpoints of overflowed sessions were there (a pending cached one of the source, say)
                env.line(f"restore_skipped session_id={session.id} reason={CONTEXT_OVERFLOW}")
            earlier = overflowed or session.state == "resuming" or await restarted(env.sessions, session, request)
            reason = CONTEXT_OVERFLOW if overflowed else "context_missing"
            return await self.fallback(session, request, reason) if earlier else None
        object_id = chosen.object_id
        try:
            restored = await self.restore_with_retry(session, chosen, ref)
        except RestoreFailed as failed:
            return await self.fallback(session, request, failed.reason)
        request.pop("resume_claude_session_id", None)
        where = await self._where(session, restored)
        request["restore"] = {
            "claude_session_id": restored.context.claude_session_id,
            "object_id": object_id,
            "note": fit_note(restored_line(restored, where=where, stale=stale, failover=failover), restored),
        }
        detail = audit_detail(restored, object_id=object_id, stale=stale, desired=env.sessions.desired)
        if where == "golden" and failover is None and "vm_switch" in (env.sessions.desired or {}):
            detail["moved"] = "golden"  # only to a hub that knows the field (it names `vm_switch`, ADR-093 section 4)
        async with env.sessions.transaction() as conn:
            await store.set_restored(
                conn,
                session_id=session.id,
                task_id=session.task_id,
                org_id=session.org_id,
                wg_id=session.wg_id,
                object_id=object_id,
                audit=detail,
            )
        env.line(
            f"context_restored session_id={session.id} object_id={object_id}"
            f" workspace={restored.workspace_state} stale={str(stale).lower()}"
            f" failover={str(failover is not None).lower()} repos={len(restored.context.references)}"
        )
        return "restored"

    async def _where(self, session: LocalSession, restored: Restored) -> str:
        if restored.manifest["author"] != self.env.device_id:
            return "other_device"
        async with self.env.sessions.transaction() as conn:
            origin = await records.get(conn, str(restored.manifest["session"]))
        if origin is not None and origin.vm_id == session.vm_id:
            return "same_vm"
        if origin is not None and origin.vm_id is not None:
            successor = await vm_records.switched_to(self.env.db, origin.vm_id)
            if successor is not None and successor == session.vm_id:
                return "golden"
        return "other_vm"

    @staticmethod
    def _add_line(request: dict[str, Any], line: str) -> None:
        harness = request["harness"]
        harness["context_markdown"] = str(harness["context_markdown"]).rstrip("\n") + "\n" + line

    async def fallback(self, session: LocalSession, request: dict[str, Any], reason: str) -> str:
        """The reported emergency path: a fresh session told to read the task's messages - when the checkpoint could
        not be used (`restore_failed`) also to take the workspace from the task's branch (`RESTORE_FAILED_LINE`)."""
        env = self.env
        self._add_line(request, RESTART_LINE.format(task_id=session.task_id))
        if reason == "restore_failed":
            self._add_line(request, RESTORE_FAILED_LINE)
        elif reason == MODEL_FAMILY_CHANGED:
            self._add_line(request, MODEL_FAMILY_LINE)
        elif reason == CONTEXT_OVERFLOW:
            self._add_line(request, CONTEXT_OVERFLOW_LINE)
        body = audit_body(
            action=FALLBACK, result="failed", task_id=session.task_id, session_id=session.id, detail={"reason": reason}
        )
        async with env.sessions.transaction() as conn:
            await env.sessions.outbox.enqueue(conn, "audit", body)
        env.line(f"context_fallback session_id={session.id} reason={reason}")
        return reason

    # -- waiting for the final checkpoint ------------------------------------------------------------------------

    async def wait_final(self, session: LocalSession, source: str, ref: Ref | None) -> tuple[Ref | None, bool]:
        """Wait for the final checkpoint of `source` (see the module docstring); the hub reference to use and
        whether the wait ran out (`stale`)."""
        env = self.env
        async with env.sessions.transaction() as conn:
            local = await records.get(conn, source)
        if local is None:
            return await self._wait_hub(session, source, ref)
        while not await self._settled(local, own=source == session.id):
            if env.clock() >= self.deadline:
                env.line(f"context_wait_timeout session_id={session.id} source={source}")
                return ref, True
            await env.sleep(LOCAL_STEP_S)
            async with env.sessions.transaction() as conn:
                local = await records.get(conn, source) or local
        return ref, False

    async def _settled(self, source: LocalSession, *, own: bool) -> bool:
        if not own and source.state not in SETTLED_STATES:
            return await self._vm_down(source)
        async with self.env.sessions.transaction() as conn:
            due = await store.pending(conn, source.id)
        return not due or await self._vm_down(source)

    async def _vm_down(self, source: LocalSession) -> bool:
        """The source's VM does not run (a due checkpoint of it cannot be taken now)."""
        vm = None if source.vm_id is None else await vm_records.get(self.env.db, source.vm_id)
        return vm is None or vm.state != "running"

    async def _wait_hub(self, session: LocalSession, source: str, ref: Ref | None) -> tuple[Ref | None, bool]:
        env = self.env
        while ref is None or ref.session_id != source:
            if env.clock() >= self.deadline:
                env.line(f"context_wait_timeout session_id={session.id} source={source}")
                return ref, True
            await env.sleep(HUB_STEP_S)
            try:
                answer = await env.hub.request("GET", STATE_TARGET)
                found = _entry(answer, session.id)
                ref = parse_ref(None if found is None else found.get("context")) or ref
            except (HubRefusal, HubTransportError, wire.ResponseInvalid) as failed:
                env.line(f"context_wait_read_failed session_id={session.id} error={type(failed).__name__}")
        return ref, False

    # -- candidates ----------------------------------------------------------------------------------------------

    async def candidates(self, session: LocalSession, source: str | None, ref: Ref | None) -> list[Candidate]:
        env = self.env
        async with env.sessions.transaction() as conn:
            cached = await store.objects_of_task(conn, session.task_id)
            ref_session = None if ref is None or ref.session_id is None else await records.get(conn, ref.session_id)
        found = [
            Candidate(
                object_id=row.object_id,
                key=order_key(
                    object_id=row.object_id,
                    session_id=row.session_id,
                    own=session.id,
                    source=source,
                    session_time=row.session_created_at or _moment(row.manifest.get("ts")),
                ),
                cached=row,
            )
            for row in cached
        ]
        if ref is not None:
            time = ref_session.created_at if ref_session is not None else _moment(ref.created_at)
            key = order_key(
                object_id=ref.object_id, session_id=ref.session_id, own=session.id, source=source, session_time=time
            )
            found.append(Candidate(object_id=ref.object_id, key=key, cached=None))
        return found

    # -- restore -------------------------------------------------------------------------------------------------

    async def restore_with_retry(self, session: LocalSession, chosen: Candidate, ref: Ref | None) -> Restored:
        """`restore`; a cached copy that fails its checks is read from the hub once more when the hub holds it."""
        family = ref.family if ref is not None and ref.object_id == chosen.object_id else None
        try:
            return await self.restore(session, chosen.object_id, chosen.cached, family)
        except RestoreFailed as failed:
            cached = chosen.cached
            at_hub = cached is not None and (
                cached.state == "committed" or (ref is not None and ref.object_id == cached.object_id)
            )
            if not at_hub or failed.reason not in ("context_invalid", "context_unavailable"):
                raise
            self.env.line(f"cache_unusable object_id={chosen.object_id} reason={failed.reason}")
            return await self.restore(session, chosen.object_id, None, family)

    async def _refuse(
        self, session: LocalSession, object_id: str, cached: StoredObject | None, family: str | None
    ) -> None:
        """`RestoreFailed` for a checkpoint this device does not restore (ADR-791, `model_family_changed`): one of a
        session it ended for serving across provider families, whatever the hub offered, or one whose conversation is
        of another family than the one the restoring session is bound to (`family` the hub named, else that of the
        checkpoint's session on this device); or one a failed start makes it leave out (`store.restore_refused`,
        `restore_failed`). A source from before the binding that ran a model of the other family than its access counts
        as crossed (`_crossed_unbound`)."""
        async with self.env.sessions.transaction() as conn:
            source = None if cached is None else cached.session_id
            mine = _family(await store.access_of(conn, session.id))
            found = await store.access_of(conn, source)
            theirs = _family(found) or family
            crossed = await store.crossed(conn, source) or _crossed_unbound(self.env.sessions.catalog, found)
            if crossed or (mine is not None and theirs is not None and mine != theirs):
                self.env.line(f"restore_skipped session_id={session.id} object_id={object_id} reason=model_family")
                raise RestoreFailed(MODEL_FAMILY_CHANGED)
            if await store.restore_refused(conn, session.task_id, object_id, session.id):
                self.env.line(f"restore_skipped session_id={session.id} object_id={object_id} reason=start_failed")
                raise RestoreFailed("restore_failed")

    async def restore(
        self, session: LocalSession, object_id: str, cached: StoredObject | None, family: str | None = None
    ) -> Restored:
        env = self.env
        await self._refuse(session, object_id, cached, family)
        expanded: gitpart.Expanded | None = None
        # sealed with the task's key (`sealfile`, ADR-776 section 2b)
        scratch = await bulkio.run(bulkio.make_scratch, env.scratch, session.task_id, "ctx-")
        try:
            tar = scratch / "context.tar"
            seal = sealfile.seal_for(tar)
            manifest, fetched = await self.fetch_verified(session, object_id, cached, tar)
            try:
                context = await offload.inspect(tar, self._limits(), seal=seal)
            except archive.ArchiveInvalid:
                raise RestoreFailed("context_invalid") from None
            if context.task_id != session.task_id or context.session_id != manifest["session"]:
                raise RestoreFailed("context_invalid")
            async with env.sessions.transaction() as conn:
                target = await records.agent_version(conn, session.vm_id)
            if not compatible(context, target, self.program):
                raise RestoreFailed("version_incompatible")
            staged, expanded = await self._for_stage(context, tar, seal)
            await self._stage(session, staged)
            if expanded is not None:
                async with env.sessions.transaction() as conn:
                    await gittree.adopt(conn, session.id, expanded.bases)
            if context.references:  # the next checkpoint names them again until the session checks them out
                async with env.sessions.transaction() as conn:
                    await gittree.adopt_references(
                        conn,
                        session.id,
                        [(item.dir, item.repo, item.branch, item.commit, item.head) for item in context.references],
                    )
            if fetched is not None:
                async with env.sessions.transaction() as conn:
                    await store.insert_object(
                        conn,
                        manifest=manifest,
                        sig=fetched,
                        source="fetched",
                        state="committed",
                        size=cast(int, manifest["size"]),
                        at=env.now(),
                    )
        except BaseException:
            if cached is None:
                async with env.sessions.transaction() as conn:
                    known = await store.get_object(conn, object_id)
                if known is None:
                    await bulkio.run(env.cache.remove, object_id)
            raise
        finally:
            await bulkio.run(bulkio.remove_scratch, scratch)
        if expanded is None:
            return Restored(object_id=object_id, context=context, manifest=manifest)
        return Restored(
            object_id=object_id,
            context=context,
            manifest=manifest,
            pending=tuple(expanded.pending),
            dropped=tuple(expanded.dropped),
        )

    async def _for_stage(
        self, context: archive.Context, tar: Path, seal: sealfile.Seal | None
    ) -> tuple[Path, gitpart.Expanded | None]:
        """The archive the guest stages: a checkpoint sealed before 2026-12-12 expanded from the device's copies
        (HOT-37; a blob the device lacks leaves its repository pending), one without workspace (since 2026-12-12)
        without its `git.json` (the guest's stage takes no other top-level member; the reference stays here), always
        with an empty `work/` (the guest's restore then replaces a workspace the sandbox still has) and with
        `gitpart.REFERENCES_FILE` when it names repositories (`references_file_text`), any other as it is."""
        if context.git:
            staged = tar.with_name("expanded.tar")
            return staged, await offload.expand(tar, staged, self.env.blobs, self._limits(), seal=seal)
        if context.workspace == gitpart.WORKSPACE_NONE:
            # with or without references an empty `work/` is staged, so a restore into a sandbox that still has a
            # workspace (a suspended session restored under its own ID, A -> B -> A) replaces it: "your workspace
            # starts empty" holds
            staged = tar.with_name("unreferenced.tar")
            text = references_file_text(context) if context.references else None
            await offload.unreferenced(tar, staged, self._limits(), references=text, seal=seal)
            return staged, None
        return tar, None

    def _limits(self) -> Any:
        return archive.limits_for(self.env.transcript_bytes, self.env.workspace_bytes)

    async def _stage(self, session: LocalSession, tar: Path) -> None:
        env = self.env
        vm = None if session.vm_id is None else await vm_records.get(env.db, session.vm_id)
        if vm is None:
            raise RestoreFailed("restore_failed")
        size = await bulkio.run(sealfile.plain_size, tar)
        key = await folders.folder_key(env.db, session)  # the staging encrypted as the session's folder (ADR-776 4)
        try:
            async with await env.sessions.client(vm) as guest:
                await guest.stage_context(session.id, bulkio.read_chunks(tar, READ_BYTES), size, folder_key=key)
        except GuestError as refused:
            env.line(f"stage_refused session_id={session.id} error={refused.code}")
            raise RestoreFailed("restore_failed") from None

    async def _hub(self, target: str) -> dict[str, object]:
        """A hub read, retried while the failure is transient and `wait_s` has not passed (see the module
        docstring); `context_unavailable` when it does not succeed."""
        env = self.env
        delay = FETCH_BACKOFF_S
        while True:
            try:
                return await env.hub.request("GET", target)
            except HubRefusal as refused:
                env.line(f"fetch_refused target={target} code={refused.code}")
                if refused.code not in TRANSIENT_CODES:
                    break
            except HubTransportError as failed:
                env.line(f"fetch_failed target={target} {failed.describe()}")
            if env.clock() + delay > self.deadline:
                break
            await env.sleep(delay)
            delay = min(FETCH_BACKOFF_CAP_S, delay * 2)
        raise RestoreFailed("context_unavailable")

    def _author_key(self, session: LocalSession, author: object, epoch: object) -> bytes:
        """The signing key of the author device, which must have been assigned to the workgroup in a log state of the
        manifest's epoch (review no. 17); an epoch newer than the verified log is `context_unavailable` (the log may
        lag behind), anything else `context_invalid`."""
        book = self.env.sessions.book
        log = book.log(session.org_id)
        if log is None or not isinstance(author, str) or author in book.excluded(session.org_id):
            raise RestoreFailed("context_invalid")
        if isinstance(epoch, int) and epoch > log.states[-1].epoch("wg", session.wg_id):
            raise RestoreFailed("context_unavailable")  # an epoch this device's log does not know yet
        of_epoch = (state for state in reversed(log.states) if state.epoch("wg", session.wg_id) == epoch)
        for state in of_epoch:
            principal = state.principals.get(author)
            if principal is not None and principal.kind == "device" and state.assigned(author, session.wg_id):
                return b64u_decode(principal.sig, 32)
        raise RestoreFailed("context_invalid")

    async def fetch_verified(
        self, session: LocalSession, object_id: str, cached: StoredObject | None, tar: Path
    ) -> tuple[dict[str, Any], str | None]:
        """Download (or read) and verify the checkpoint into `tar`; the manifest and - for a download - its
        signature (the caller caches the object once it was used)."""
        env = self.env
        if cached is not None:
            raw_manifest: object = cached.manifest
            sig: object = cached.sig
        else:
            answer = await self._hub(f"/v1/device/contexts/{object_id}")
            raw_manifest, sig = answer.get("manifest"), answer.get("sig")
        try:
            author, epoch = _field(raw_manifest, "author"), _field(raw_manifest, "epoch")
            manifest = crypto.verify_manifest(raw_manifest, sig, self._author_key(session, author, epoch))
        except CryptoError:
            raise RestoreFailed("context_invalid") from None
        ids = (manifest["object"], manifest["org"], manifest["wg"], manifest["task"])
        if ids != (object_id, session.org_id, session.wg_id, session.task_id):
            raise RestoreFailed("context_invalid")
        epoch_number = cast(int, manifest["epoch"])
        async with env.sessions.transaction() as conn:
            key = await load_scope_key(conn, env.sessions.storage_key, "wg", session.wg_id, epoch_number)
        if key is None:
            raise RestoreFailed("context_unavailable")
        k_ctx = crypto.context_key(key, b64u_decode(manifest["salt"], SALT_BYTES), object_id)
        hashes: list[bytes] = []
        size = 0
        with sealfile.open_write(tar) as out:
            inflater = archive.Inflater(out, archive.archive_bytes(self._limits()))
            for index in range(cast(int, manifest["chunks"])):
                chunk = await self._chunk(session.task_id, object_id, index, cached is None)
                hashes.append(crypto.chunk_hash(chunk))
                size += len(chunk)
                if size > cast(int, manifest["size"]):
                    raise RestoreFailed("context_invalid")
                try:
                    await bulkio.run(_open_into, inflater, k_ctx, object_id, index, chunk)
                except (CryptoError, archive.ArchiveInvalid):
                    raise RestoreFailed("context_invalid") from None
            if size != manifest["size"] or crypto.digest_of_hashes(hashes) != manifest["digest"]:
                raise RestoreFailed("context_invalid")
            try:
                await bulkio.run(inflater.finish)
            except archive.ArchiveInvalid:
                raise RestoreFailed("context_invalid") from None
        return manifest, None if cached is not None else str(sig)

    async def _chunk(self, task_id: str, object_id: str, index: int, download: bool) -> bytes:
        env = self.env
        found = None if download else await bulkio.run(env.cache.read_chunk, task_id, object_id, index)
        if found is not None:
            return found
        answer = await self._hub(f"/v1/device/contexts/{object_id}/chunks/{index}")
        try:
            data = b64u_decode(answer.get("ct"))
        except CryptoError:
            raise RestoreFailed("context_invalid") from None
        if download:
            await bulkio.run(env.cache.write_chunk, task_id, object_id, index, data)
        return data


def _open_into(inflater: archive.Inflater, k_ctx: bytes, object_id: str, index: int, chunk: bytes) -> None:
    inflater.feed(crypto.open_chunk(k_ctx, object_id, index, chunk))


def _field(manifest: object, name: str) -> object:
    return manifest.get(name) if isinstance(manifest, Mapping) else None


def _entry(answer: Mapping[str, object], session_id: str) -> Mapping[str, Any] | None:
    sessions = answer.get("sessions")
    for item in sessions if isinstance(sessions, list) else ():
        if isinstance(item, dict) and item.get("session_id") == session_id:
            return item
    return None


def refused_object(entry: Mapping[str, Any] | None) -> str | None:
    """The desired entry's `context_refused.object_id`: the checkpoint the hub does not let this session restore
    (`agent_hub.contexts.start_failures`); None when absent or malformed (an older hub never sends it)."""
    found = None if entry is None else entry.get("context_refused")
    value = found.get("object_id") if isinstance(found, Mapping) else None
    try:
        return wire.uuid_text(value, "sessions")
    except wire.ResponseInvalid:
        return None


Access = tuple[str | None, str | None, str | None] | None
"""`(bound_family, model_access, model_id)` of a session on this device (`store.access_of`)."""


def _family(found: Access) -> str | None:
    """The provider family of a session on this device (`store.access_of`): its binding, else the family of the access
    it ran on (a session from before the binding), None when neither is known."""
    if found is None:
        return None
    bound, kind, _model = found
    return bound if bound is not None else FAMILY_OF.get(str(kind))


def _crossed_unbound(catalog: Any, found: Access) -> bool:
    """A session from before the binding that ran a model of the other family than its access (ADR-791 section 5, as
    the hub's `start_failures.conversation`): its conversation crossed families."""
    if found is None or found[0] is not None:
        return False
    family = _family(found)
    return family is not None and foreign(catalog, family, found[2])


def overflowed_sessions(entry: Mapping[str, Any] | None) -> frozenset[str]:
    """The desired entry's `overflowed_sessions`: the task's sessions none of whose checkpoints may be restored, cached
    ones included, whatever the entry offers or refuses (ADR-064 section 1a); empty when absent (none, or an older
    hub). A malformed list is `wire.ResponseInvalid`, like every malformed part of the desired state."""
    value = None if entry is None else entry.get("overflowed_sessions")
    if value is None:
        return frozenset()
    if not isinstance(value, list):
        raise wire.ResponseInvalid("overflowed_sessions")
    return frozenset(wire.uuid_text(item, "overflowed_sessions") for item in value)


def _session_of(item: Candidate, ref: Ref | None) -> str | None:
    """The session a candidate checkpoint belongs to: its cached copy's, else the hub's reference's."""
    if item.cached is not None:
        return item.cached.session_id
    return ref.session_id if ref is not None and ref.object_id == item.object_id else None


def refused_reason(entry: Mapping[str, Any] | None) -> str | None:
    """The desired entry's `context_refused.reason` (ADR-791: `MODEL_FAMILY`; ADR-064 section 1a: `CONTEXT_OVERFLOW`),
    None when absent (a refusal after a failed start, or an older hub) or of another value."""
    found = None if entry is None else entry.get("context_refused")
    value = found.get("reason") if isinstance(found, Mapping) else None
    return str(value) if value in (MODEL_FAMILY, CONTEXT_OVERFLOW) else None


def _source(session: LocalSession, entry: Mapping[str, Any] | None) -> str | None:
    """The session whose conversation this one continues (see the module docstring)."""
    if session.state == "resuming":
        return session.id
    found = None if entry is None else entry.get("resume_from")
    return found if isinstance(found, str) else None


async def observe(conn: Any, outbox: Any, session: LocalSession, body: Mapping[str, Any]) -> str | None:
    """The restore part of a guest `session.state` record of a main session (`session_state.py`): `audited` when the
    restored agent starts (its `session.context_restored` row is sent), `started` once it ran, `failed` when it
    failed inside its start window (that checkpoint is not tried again on this device); None otherwise."""
    state = body.get("state")
    if state == "agent_starting":
        detail = await store.take_restore_audit(conn, session.id)
        if detail is None:
            return None
        audit = audit_body(action=RESTORED, result="ok", task_id=session.task_id, session_id=session.id, detail=detail)
        await outbox.enqueue(conn, "audit", audit)
        return "audited"
    if state in STARTED_STATES:
        await store.mark_restore_started(conn, session.id)
        return "started"
    if state == "failed" and body.get("reason") in FAILED_START_REASONS:
        return "failed" if await store.mark_restore_failed(conn, session.id) else None
    return None
