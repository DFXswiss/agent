"""Context checkpoints and pull-request links at the hub (ADR-072 sections 3, 5, 6 and 8; 03-api.md sections 4.6, 6.1).

**Upload** (`PUT /v1/device/contexts/{object}/chunks/{index}` `{session_id, ct}`, `device:session`): the session must
exist (`404 not_found`), run or have run on the calling device and lie in a workgroup the device is assigned to
(`403 forbidden`, rule E7 of events), and be a main session (`400 request_invalid` at `/session_id`; subagents are
not checkpointed). The first chunk creates the object (`uploading`) for that session and device; another session or
device under the same object ID is `409 id_conflict`. A chunk is stored once: the identical bytes again answer
`replayed: true`, other bytes at a stored index (or any chunk after the commit) `409 id_conflict`. A sealed chunk is
at least 29 bytes (`400 request_invalid` at `/ct`) and at most `CHUNK_CT_BYTES` (`413 size_exceeded`). Quotas
(`413 quota_exceeded` with `detail.quota {scope, limit, used}`): the sealed bytes of one checkpoint stay within
`AGENT_HUB_CONTEXT_MAX_OBJECT_BYTES` (the only kind the hub takes since 2026-12-12; a log or a workspace copy is
refused, ADR-080 and ADR-631, addenda), those of every checkpoint of the organisation within
`AGENT_HUB_CONTEXT_ORG_BYTES` (checked under a per-organisation advisory lock, so parallel uploads cannot overshoot;
the lock is taken after the bytes are on the disk, so no upload waits for the disk of another, ADR-5846).
A refusal for a quota is recorded: the route writes the audit row `session.context_refused {reason, scope, limit, used,
requested, piece, declared?}` (actor the device, result `denied`) in a transaction of its own, after the refused one was
rolled back.
A checkpoint above the object limit - 32 MiB by default (ADR-111 addendum 2026-12-08, rule E-67) - is refused and
stays on its runner device: the runner never completes a refused object (it ends it `refused` and keeps its local
copy). The refusal deletes nothing; what the upload stored before stays like any unfinished upload.
A chunk may declare `size`, the sealed bytes of the whole object (its manifest's `size`; a runner sends it to a hub
whose device state names the section `contexts`, `agent_hub.contexts.device_state`): an object declared above its
limit is refused at the first chunk it sends, before anything of it is stored, with the same `413`; its audit row
names the declared size as well (`declared`). On 2026-12-08 the refusal came only at the chunk that crossed 32 MiB:
each refusal read in the audit had first stored 15 chunks (30 MiB) that nothing could complete, up to about 200 such
refusals an hour (ADR-111, addendum "a refused checkpoint stores nothing"). A chunk without `size` (an older runner)
is checked as before.

Every accepted chunk is recorded in its own transaction with its position (`agent_hub.audit.pieces.record`), also one
stored before; the audit row that names the positions of the upload is written by its commit, else at the end of their
window.

**Commit** (`POST /v1/device/contexts/{object}/commit` `{manifest, sig}`, same rights; exactly ADR-072 section 3): the
object must exist (`404`) and belong to the calling device (`403`); the manifest has the format of
`agent_hub.crypto.context` (`400 header_invalid`/`non_ascii`) and names exactly the object's IDs (`object`, `org`,
`wg`, `task`, `session`, `author` = the device) and an epoch of the workgroup (`400 request_invalid` with the
pointer); the signature verifies with the device's Ed25519 key (`401 signature_invalid`); `chunks` equals the number
of stored chunks with the indexes `0..chunks-1`, `size` their sealed bytes and `digest` the digest over their stored
SHA-256 in index order (`400 request_invalid` at the field). The object becomes `complete`; the same manifest and
signature again answer `replayed: true`, anything else after the commit is `409 id_conflict`. In the same transaction,
one commit of the task at a time, the commit deletes the complete checkpoints of the task beyond the newest
`AGENT_HUB_CONTEXT_KEEP` (default 1, HOT-37). Never deleted are the one just committed and a checkpoint the hub pinned
for a successor after a device failure (`session.restore_object`, ADR-087 section 3) while that successor has no
complete checkpoint of its own (HOT-37). The audit row `session.context_saved {chunks, size, pruned}` names the device.
A deleted checkpoint, log or upload moves to `hub.context_object_removed` (rule E-66, migration
`20261210092541_removed_archives`), where no reader looks. Its chunks move to `hub.context_chunk_removed` unless a newer
complete checkpoint of the same session supersedes it - the last checkpoint of each session, logs and uploads keep
them, the checkpoints this commit supersedes do not (decision B of 2026-12-14, migration
`20261214164822_narrow_archives`, decided at the commit).

**The bytes lie outside the database** (ADR-5846, `agent_hub.storage.blobs`): the row of a piece keeps `object_id`,
`chunk_index`, `sha256`, `size` and `place`, and the sealed bytes lie in the hub's store (`place` `store`), never in
`ct`. `put_chunk` writes the bytes first - under the object's lock (`blobs.hold`), durably - and the row after them, so
a row never names bytes that are not there; a transaction that fails after the write leaves a file without a row, which
the sweep sets aside and removes later (`agent_hub.storage.blob_check`). A stored index is compared by its SHA-256,
so a replay reads no bytes. Other bytes at an index whose file an archived row of the same object still names are
`409 id_conflict` as well: they would replace that file. A read returns the bytes only when they have the SHA-256 (and
the size) of the row; bytes that are missing or differ fail the request loudly (`blobs.Missing`, `blobs.Damaged`: an
error of the hub, counted in `agent_hub_blob_store_read_failures_total`), never as `404`. A piece stored before keeps
its bytes in `ct` (`place` `column`) and is read from there. Nothing here deletes a file: every removal removes rows as
before, and the file of a piece goes only after its row is gone from the live table and from the archive.

**Newest first** means: ordered by the creation time of the checkpoint's session at the hub, then by the object ID
(UUIDv7, chosen by the session's own device), both descending - never by a device clock or by the time of the commit.
A checkpoint of an earlier session that a device uploads late (it was offline while the task went on elsewhere) never
supersedes or displaces those of its successor. The same order lists a task's checkpoints, picks the `context` of the
device state and decides what the pruning keeps.

**Download** (`GET /v1/device/contexts/{object}` and `…/chunks/{index}`, `device:wg`): a complete checkpoint of a
workgroup the device is assigned to - a restore may run on any device of the workgroup; anything else (a log too) is
`404`.

**No logs and no workspace copies** (owner decision of 2026-12-12: the hub stores no copy of code, also not encrypted;
ADR-080 and ADR-631, addenda of 2026-12-12): a chunk names no kind but `context` (`kind: "log"` and `kind: "workspace"`
are refused `400 request_invalid` by the route), a chunk for an object of another kind is `409 id_conflict`, and the
commit of an object of another kind (an upload a runner began before) is `400 request_invalid` at `/kind`, so no log and
no workspace copy is completed. What the hub stored before stays (rule E-66): members with `task:read` still read a
complete log of the task stored before (`task_log`, `task_log_chunk`; the hub holds no key), a workspace copy stays
unread, and neither `expire` nor the retention of closed tasks (`agent_hub.storage.contexts.closed`) takes a workspace
copy.
Since the owner's decision of 2026-12-15 the operator may remove such logs by hand (class `log-stored` of
`agent_hub.storage.classes`); a removed log is no longer readable.

**Pull-request links** (`POST /v1/device/pr-links` `{session_id, epoch, tag, sealed?}`, `device:session` as above,
but also from a subagent session - the runner registers every pull request with the session that opened it, and before
DRAFT-PR a subagent's link was refused with `400 request_invalid` at `/session_id`, so its task never learned it):
the tag is stored for the session's workgroup and an epoch of it (`400 request_invalid` at `/epoch`) with the sealed
body when the runner sends one (04-crypto.md section 4.11a; NULL from an older runner); the same tag for the same task
again is `replayed`, for another task `409 id_conflict` (the first task keeps the link). A replay by the session that
registered the link, with another sealed body, replaces only that body (CI-02: a runner seals a pull request its
session adopted again, now marked adopted; audited `session.pr_resealed {epoch}`); task, session, epoch, tag and time
stay. A tag a person linked before
is **replaced** by the device's link (the creating task is the true origin, ADR-084 section 1): the row takes the
device's task, session and body, loses `linked_by` and gets the new time, audited `pr.linked {epoch, replaced: true}`;
a new device link is audited `session.pr_linked {epoch}` as before. A link of a session that found the pull request
open or only brought its base in becomes the creating session's once that one registers its creation (`take_adopted`),
audited the same way as a replaced one.

A person links a pull request by its address (`link_by_user`, `wg:write` checked by the route) with
`{epoch, tag, sealed, task_id}`: the task must lie in the workgroup (`400 request_invalid` at `/task_id`) and the
epoch must be the workgroup's current one (`400 epoch_stale`), so a client never adds a link under a key the
workgroup has rotated away from. A new row answers `created: true` (audit `pr.linked {epoch, replaced: false}`, actor
the user); a tag linked already under that epoch answers `created: false` with the existing row, whoever made it -
an existing link is never moved silently. `unlink` removes a person's link (`pr.unlinked {epoch}`); a link the device
registered is a fact of the task and stays (`409 id_conflict`); an unknown one is `404 not_found`.

A device assigned to the workgroup reads one tag with `device_pr_link` (`GET /v1/device/pr-links/{wg}/{epoch}/{tag}`,
`device:wg`; the CI controller's attribution of a pull request created on another device, spec 16 section 18.6); for
any other workgroup the tag names nothing (`404 not_found`). Its row also carries `opened_as`, how the link's session
came to the pull request, and `opened_as_by_id` (contracts/changes/PR-LINK-OPENED-AS.md).

Members read (`wg:read`, checked by the route) one tag with `pr_link` and the links of a workgroup or of one of its
tasks with `list_links`: newest first by `created_at`, then epoch and tag descending, pages of at most `LIST_MAX`
rows with an opaque cursor (the position of the last row; a malformed cursor is `400 request_invalid` at `/cursor`).
A row is `pr_link_row`: `{epoch, tag, sealed, task_id, session_id, linked_by, created_at, outcome, outcome_at, watch}`,
exactly one of `session_id` and `linked_by` set. `outcome` (`merged` or `closed`) and `outcome_at` (GitHub's time of
it) are what the device that registered the link reported (`agent_hub.tasks.completion`), both null while the pull
request is open or nothing was reported (a person's link always); a merge the hub booked from the conflict watch
before the device reported it carries the hub's time of the read until the device brings GitHub's (`completion.
settle_watched`): a client shows a link with an outcome as it is and
asks no device for its state (contracts/changes/PR-LINKS.md, rule E-58 of the concept, `KONZEPT.md#e-58`). `watch` is
the merge state the conflict watch keeps for the link (ADR-608, `agent_hub.contexts.watch.watches`, null before its
first report). These are the only things in clear about it; nothing about the pull request itself (repository,
number, title, URL) is. The list and the single read carry `watch`; the row a person's link answers with
(`link_by_user`) and the CI-02 device route's row do not (`watch` is optional in the contract).

The list (`list_links`) also carries per row, for the pull-request pages of a workgroup (calm pages WP-6, the owner's
order of 2026-12-14): `assignee_id`, the responsible person a member set for the link by hand (null: the responsible
person of its task, which the client takes from the task as for a task - its `assignee_id`, else who opened it), and
what the job `contexts.link_states` stored (`states`; `agent_hub.contexts.linkstates` holds its rules): whether the
hub holds the pull request as open, ended or unknown, why, its age class, and the kept merge state, `untold`, the
auto-merge and the obligation of the link. The lists by state (`state=open`,
`unknown` or `obligation`), their figures (`counts`), persons and totals are those stored rows, selected and sorted; no
request counts a link or compares its age with a clock (KONZEPT E-101).
A pull request linked under several key epochs of the workgroup is one row of these lists and counts once in each
figure, by the rule of `agent_hub.contexts.same` (contracts/changes/PR-LINK-SAME.md); `aliases` of a device's link name
its other tags.
`set_assignee` (`PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/assignee`, `task:write` in the workgroup, the right a
task's person is changed with) stores the person, an active user member of the organization as for a task
(`agent_hub.tasks.fields.check_assignee`, else `400 request_invalid` at `/assignee_id`), or null; a change is audited
`pr.assignee {epoch, assignee_id}`, the same value again changes nothing.
While the feature `pulls_stale_by_person` is on (contracts/changes/PR-STALE-BY-PERSON.md) every row of the list, the
link of `link_by_user` and the answer of `set_assignee` also carry `person_id`, the link's responsible person by the
hub's one rule (`responsible_sql`), and the first page of a workgroup's open list carries `stale_people`, the links of
`counts.stale` per person, a stored figure as well.

The task row carries the number of the task's links and of those without an outcome (`agent_hub.sessions.rows`,
`pr_links`, `pr_open`), and the "no PR" mark (contracts/changes/DRAFT-PR.md, `no_pr_at`) is derived from the links as
well, so every change of a task's links - a device's new or replacing link, a person's link or unlink, and an outcome
(`agent_hub.tasks.completion`) - records the task's `task` frame (`mark_frame`), and the task list and the situation
view show the new counts and drop or show the badge at once.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit import pieces, recorder
from agent_hub.audit.chain import AuditRow, DetailValue, append_audit, append_audits
from agent_hub.contexts import same, watch
from agent_hub.crypto import context
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical, format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.device.access import DeviceView
from agent_hub.errors import HubError
from agent_hub.events.read import stored_json
from agent_hub.pulls import age
from agent_hub.sessions import rows
from agent_hub.sessions.effects import Effects
from agent_hub.sessions.taskstate import LINKS_SIGNAL
from agent_hub.storage import blobs

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub.contexts")
STALE_UPLOAD = timedelta(hours=6)
"""An upload without a new chunk for this long is removed by the job `contexts.expire`."""
CONTEXT_LOCK = 742180233
"""First key of the two-key advisory lock that serialises the quota check of one organisation."""
COMMIT_LOCK = 742180234
"""First key of the two-key advisory lock that serialises the commits (and their pruning) of one task."""
_NEWEST_FIRST = (
    " FROM hub.context_object o JOIN hub.session s ON s.id = o.session_id WHERE o.task_id = %s"
    " AND o.state = 'complete' AND o.kind = 'context' ORDER BY s.created_at DESC, s.id DESC, o.id DESC"
)
"""The complete checkpoints of a task, newest first (module docstring)."""
UNPINNED = (
    "NOT EXISTS (SELECT 1 FROM hub.session p WHERE p.task_id = o.task_id AND p.restore_object = o.id"
    " AND NOT EXISTS (SELECT 1 FROM hub.context_object q WHERE q.session_id = p.id AND q.kind = 'context'"
    " AND q.state = 'complete'))"
)
"""A condition on the checkpoint `o`: no successor still waits to restore it (module docstring, ADR-087 section 3)."""
SAVED = "session.context_saved"
PR_LINKED = "session.pr_linked"
RESEALED = "session.pr_resealed"
LINKED = "pr.linked"
UNLINKED = "pr.unlinked"
ASSIGNED = "pr.assignee"
LIST_DEFAULT = 100
LIST_MAX = 200
PEOPLE_MAX = 50
"""The most persons a short answer of `stale_people` and `open_people` may ask for (`people` of the list)."""
PEOPLE_LISTED = 10_000
"""The most persons `stale_people` and `open_people` name without `people` (the contract's `maxItems`)."""
NOBODY = UUID(int=0)
"""The `person_id` of a figure over the links of everybody (`hub.pr_link_figure`)."""
PEOPLE, UNREAD = "people", "unread"
"""Two stored figures: the persons with an open pull request, and the open links without a kept watch state (the
filter `kept` `unknown`; the figure `unknown` counts the links of unknown state)."""
LISTED = ("open", "unknown", "obligation")
"""The lists of a workgroup by a stored state (`Choice.state`)."""
REASONS = ("not_core", "not_tied", "not_read_yet", "read_failed")
"""Why the state of a link is unknown (`Choice.reason`; `agent_hub.contexts.linkstates`)."""
NEWEST, OLDEST, NEED = "newest", "oldest", "need"
SORTS = (NEWEST, OLDEST, NEED)
"""The orders of a workgroup's open list (`Choice.sort`)."""
TIME_SORTS = (NEWEST, OLDEST)
"""The orders of the lists of unknown links and of open obligations and of every link of a task: by the time every link
has."""
KEPT = ("conflict", "untold", "checking", "clean", "unknown")
"""What the filter `kept` of a workgroup's open list takes (`Choice.kept`): a state the conflict watch keeps, `untold`
(past the bound of ADR-608) or `unknown` (no state kept yet)."""
AUTO = ("waiting", "merging", "stopped")
"""What the filter `auto` of a workgroup's open list takes (`Choice.auto`): the auto-merge state a row shows
(`automerge.view`; a link that is `merged` is not open). Written out, not read from `automerge`: that module may still
be loading here."""
_LINK_COLUMNS = "epoch, tag, sealed, task_id, session_id, linked_by, created_at, outcome, outcome_at"
_LINK_ORDER = {
    NEWEST: ' ORDER BY created_at DESC, epoch DESC, tag COLLATE "C" DESC',
    OLDEST: ' ORDER BY created_at, epoch, tag COLLATE "C"',
}
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
REFUSED = "session.context_refused"
_OBJECT = (
    "SELECT org_id, wg_id, task_id, session_id, author_id, state, chunks, size, manifest_text, sig, created_at,"
    " completed_at, epoch, digest, kind FROM hub.context_object WHERE id = %s"
)
CONTEXT = "context"
"""The one kind the hub takes (module docstring)."""
USED_SQL = f"SELECT COALESCE(SUM(size), 0) FROM hub.context_object WHERE org_id = %s AND kind = '{CONTEXT}'"
"""The sealed bytes an organization stores. The kind is in the text, not a parameter: only then a plan the server keeps
for every value reads the partial index `context_object_counted`, which holds the sizes and no log."""
WORKSPACE = "workspace"
"""The kind of a workspace copy stored before 2026-12-12 (kept, never read; module docstring)."""


@dataclass(frozen=True)
class Limits:
    """The quota settings (`HubConfig.context_*`)."""

    max_object_bytes: int
    org_bytes: int
    keep: int


@dataclass(frozen=True)
class SessionRow:
    """The scope of a session that runs (or ran) on the calling device."""

    org_id: UUID
    wg_id: UUID
    task_id: UUID
    session_id: UUID


def _invalid(pointer: str) -> HubError:
    return HubError("request_invalid", detail={"pointers": [pointer]})


def own_session(
    connection: Connection,
    view: DeviceView,
    device: UUID,
    session_id: str,
    *,
    main: bool = True,
) -> SessionRow:
    """The session `session_id` of the calling device in an assigned workgroup, a main session unless `main` is False
    (the callers of other areas that take a subagent's session too)."""
    row = connection.execute(
        "SELECT org_id, wg_id, task_id, id, device_id, depth FROM hub.session s WHERE s.id = %s", (session_id,)
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    if row[4] != device or not view.reads_wg(row[1]):
        raise HubError("forbidden")
    if main and row[5] != 0:
        raise _invalid("/session_id")
    return SessionRow(org_id=row[0], wg_id=row[1], task_id=row[2], session_id=row[3])


class QuotaRefused(HubError):
    """`413 quota_exceeded` for a chunk, with what the audit row `session.context_refused` names."""

    def __init__(
        self,
        session: SessionRow,
        object_id: UUID,
        *,
        scope: str,
        limit: int,
        used: int,
        requested: int,
        piece: int,
        declared: int | None = None,
    ) -> None:
        super().__init__("quota_exceeded", detail={"quota": {"scope": scope, "limit": limit, "used": used}})
        self.session = session
        self.object_id = object_id
        self.audit_detail: dict[str, DetailValue] = {
            "reason": "quota_exceeded",
            "scope": scope,
            "limit": limit,
            "used": used,
            "requested": requested,
            "piece": piece,
        }
        if declared is not None:
            self.audit_detail["declared"] = declared  # the object's size the chunk declared (`put_chunk`)


def record_refusal(connection: Connection, device: UUID, refused: QuotaRefused, now: datetime) -> None:
    """The audit row of a refused chunk (module docstring); its own transaction, the refused one is rolled back."""
    session = refused.session
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="device",
            actor_id=device,
            action=REFUSED,
            result="denied",
            org_id=session.org_id,
            wg_id=session.wg_id,
            task_id=session.task_id,
            session_id=session.session_id,
            device_id=device,
            target_kind="context",
            target_id=str(refused.object_id),
            detail=refused.audit_detail,
        ),
    )


def put_chunk(
    connection: Connection,
    view: DeviceView,
    device: UUID,
    *,
    object_id: UUID,
    index: int,
    session_id: str,
    ct: bytes,
    now: datetime,
    limits: Limits,
    blob: blobs.Store,
    size: int | None = None,
) -> bool:
    """Store one sealed chunk of a checkpoint (module docstring); True when the identical chunk was stored before.
    `size` is the sealed size of the whole object the device declares (None: not declared). The bytes go to `blob`,
    the row names them (ADR-5846)."""
    if len(ct) < context.MIN_CT_BYTES:
        raise _invalid("/ct")
    if len(ct) > context.CHUNK_CT_BYTES:
        raise HubError("size_exceeded", status=413)
    session = own_session(connection, view, device, session_id)
    # The no-op update locks an existing row and returns it in the same statement (it cannot vanish in between).
    row = cast(
        tuple[Any, ...],
        connection.execute(
            "INSERT INTO hub.context_object AS o (id, org_id, wg_id, task_id, session_id, author_id, state, created_at,"
            " updated_at, kind) VALUES (%s, %s, %s, %s, %s, %s, 'uploading', %s, %s, %s) ON CONFLICT (id) DO UPDATE"
            " SET updated_at = o.updated_at RETURNING session_id, author_id, state, size, kind",
            (object_id, session.org_id, session.wg_id, session.task_id, session.session_id, device, now, now, CONTEXT),
        ).fetchone(),
    )
    # an object of another kind (a log or a workspace copy a runner began before 2026-12-12) takes no chunk
    if row[0] != session.session_id or row[1] != device or row[4] != CONTEXT:
        raise HubError("id_conflict")
    digest = context.chunk_hash(ct)
    # the archived row of an earlier upload of the same object names the same file (ADR-5846)
    found = connection.execute(
        "SELECT sha256, true FROM hub.context_chunk WHERE object_id = %(object)s AND chunk_index = %(index)s"
        " UNION ALL SELECT sha256, false FROM hub.context_chunk_removed WHERE object_id = %(object)s"
        " AND chunk_index = %(index)s AND place = 'store' AND sha256 <> %(digest)s",
        {"object": object_id, "index": index, "digest": digest},
    ).fetchall()
    stored = next((row for row in found if row[1]), None)
    upload = pieces.Upload(
        route=pieces.CHECKPOINT,
        object_id=object_id,
        actor_kind="device",
        actor_id=device,
        org_id=session.org_id,
        wg_id=session.wg_id,
        task_id=session.task_id,
        session_id=session.session_id,
        device_id=device,
    )
    if stored is not None:
        if bytes(stored[0]) != digest:  # the same SHA-256 is the same bytes: a replay reads none
            raise HubError("id_conflict")
        pieces.record(connection, upload, index, now)
        return True
    if row[2] != "uploading" or found:  # other bytes would replace those the archive still names
        raise HubError("id_conflict")
    object_limit = limits.max_object_bytes
    # a declared size above the limit is refused at the first chunk sent, so nothing of the object is stored
    if row[3] + len(ct) > object_limit or (size is not None and size > object_limit):
        raise QuotaRefused(
            session,
            object_id,
            scope="object",
            limit=object_limit,
            used=int(row[3]),
            requested=len(ct),
            piece=index,
            declared=size,
        )

    def within_org() -> None:
        used = int(
            cast(
                tuple[int],
                connection.execute(USED_SQL, (session.org_id,)).fetchone(),
            )[0]
        )
        limit = limits.org_bytes
        if used + len(ct) > limit:
            raise QuotaRefused(
                session, object_id, scope="org", limit=limit, used=used, requested=len(ct), piece=index, declared=size
            )

    within_org()  # before the write, so a full organization writes no file; what counts is the one under the lock
    # Bytes first, then the row: a failure after the write leaves a file without a row, never a row without bytes.
    blobs.hold(connection, blobs.CONTEXT.name, str(object_id))
    blob.put(blobs.CONTEXT.name, str(object_id), index, ct)
    # The organization's lock only after the write: no other upload of the organization waits for this one's disk.
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s, hashtext(%s))", (CONTEXT_LOCK, str(session.org_id)))
    within_org()
    connection.execute(
        "INSERT INTO hub.context_chunk (object_id, chunk_index, sha256, size, place) VALUES (%s, %s, %s, %s, %s)",
        (object_id, index, digest, len(ct), blobs.STORE),
    )
    connection.execute(
        "UPDATE hub.context_object SET chunks = chunks + 1, size = size + %s, updated_at = %s WHERE id = %s",
        (len(ct), now, object_id),
    )
    pieces.record(connection, upload, index, now, first=row[3] == 0)  # a stored chunk is never empty
    return False


def _manifest(value: object) -> dict[str, object]:
    try:
        return context.check_manifest(value)
    except CryptoError as refused:
        raise HubError(refused.code) from None


def _check_ids(manifest: dict[str, object], object_id: UUID, row: tuple[Any, ...]) -> None:
    expected = {
        "object": object_id,
        "org": row[0],
        "wg": row[1],
        "task": row[2],
        "session": row[3],
        "author": row[4],
    }
    for key, value in expected.items():
        if manifest[key] != str(value):
            raise _invalid(f"/manifest/{key}")


def _check_chunks(connection: Connection, object_id: UUID, manifest: dict[str, object], row: tuple[Any, ...]) -> None:
    hashes = connection.execute(
        "SELECT chunk_index, sha256 FROM hub.context_chunk WHERE object_id = %s ORDER BY chunk_index", (object_id,)
    ).fetchall()
    if manifest["chunks"] != row[6] or [found[0] for found in hashes] != list(range(len(hashes))):
        raise _invalid("/manifest/chunks")
    if manifest["size"] != row[7]:
        raise _invalid("/manifest/size")
    if manifest["digest"] != context.digest_of_hashes([bytes(found[1]) for found in hashes]):
        raise _invalid("/manifest/digest")


def commit(
    connection: Connection,
    view: DeviceView,
    device: UUID,
    *,
    object_id: UUID,
    manifest_value: object,
    sig: str,
    now: datetime,
    keep: int,
) -> dict[str, Any]:
    """Verify and seal the upload of a checkpoint (module docstring); `{completed_at, replayed}`. `keep` complete
    checkpoints of the task stay. An object of another kind is never completed (`400 request_invalid` at `/kind`)."""
    row = connection.execute(_OBJECT + " FOR UPDATE", (object_id,)).fetchone()
    if row is None:
        raise HubError("not_found")
    if row[4] != device or not view.reads_wg(row[1]):
        raise HubError("forbidden")
    if row[14] != CONTEXT:
        raise _invalid("/kind")  # a log or a workspace copy a runner began before 2026-12-12 (module docstring)
    manifest = _manifest(manifest_value)
    if row[5] == "complete":
        if row[8] != canonical(manifest).decode("ascii") or b64u_encode(bytes(row[9])) != sig:
            raise HubError("id_conflict")
        recorder.unchanged()
        return {"completed_at": format_time(row[11]), "replayed": True}
    _check_ids(manifest, object_id, row)
    epoch = connection.execute(
        "SELECT 1 FROM hub.scope_epoch WHERE scope = 'wg' AND scope_id = %s AND epoch = %s", (row[1], manifest["epoch"])
    ).fetchone()
    if epoch is None:
        raise _invalid("/manifest/epoch")
    key = cast(tuple[bytes], connection.execute("SELECT sig_pub FROM hub.device WHERE id = %s", (device,)).fetchone())
    try:
        context.verify_manifest(manifest, sig, bytes(key[0]))
    except CryptoError as refused:
        raise HubError(refused.code) from None
    _check_chunks(connection, object_id, manifest, row)
    connection.execute(
        "UPDATE hub.context_object SET state = 'complete', epoch = %s, digest = %s, manifest_text = %s, sig = %s,"
        " completed_at = %s, updated_at = %s WHERE id = %s",
        (
            manifest["epoch"],
            manifest["digest"],
            canonical(manifest).decode("ascii"),
            b64u_decode(sig),
            now,
            now,
            object_id,
        ),
    )
    # One commit of the task at a time: each prunes with every other completed checkpoint in view.
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s, hashtext(%s))", (COMMIT_LOCK, str(row[2])))
    pruned = connection.execute(
        "DELETE FROM hub.context_object o WHERE o.id IN (SELECT o.id" + _NEWEST_FIRST + " OFFSET %s)"
        " AND o.id <> %s AND " + UNPINNED + " RETURNING o.id",
        (row[2], keep, object_id),
    ).fetchall()
    saved = AuditRow(
        at=now,
        actor_kind="device",
        actor_id=device,
        action=SAVED,
        result="ok",
        org_id=row[0],
        wg_id=row[1],
        task_id=row[2],
        session_id=row[3],
        device_id=device,
        target_kind=row[14],
        target_id=str(object_id),
        detail={"chunks": int(row[6]), "size": int(row[7]), "pruned": len(pruned)},
    )
    append_audits(connection, [*pieces.due_at_commit(connection, pieces.CHECKPOINT, object_id, now), saved])
    return {"completed_at": format_time(now), "replayed": False}


def _complete(connection: Connection, view: DeviceView, object_id: UUID) -> tuple[Any, ...]:
    row = connection.execute(_OBJECT, (object_id,)).fetchone()
    if row is None or row[5] != "complete" or not view.reads_wg(row[1]) or row[14] != CONTEXT:
        raise HubError("not_found")
    return cast(tuple[Any, ...], row)


def _described(row: tuple[Any, ...]) -> dict[str, Any]:
    return {
        "manifest": json.loads(row[8]),
        "sig": b64u_encode(bytes(row[9])),
        "created_at": format_time(row[10]),
        "completed_at": format_time(row[11]),
    }


def get_object(connection: Connection, view: DeviceView, object_id: UUID) -> dict[str, Any]:
    """`{manifest, sig, created_at, completed_at}` of a complete checkpoint of an assigned workgroup (module
    docstring)."""
    return _described(_complete(connection, view, object_id))


def piece_bytes(connection: Connection, blob: blobs.Store | None, object_id: UUID, index: int) -> bytes | None:
    """The sealed bytes of one stored piece, None when no row names it: from the store, or from `ct` for a piece
    stored before ADR-5846, and only when they have the SHA-256 (and the size) of the row. `blob` None: a process
    without a store, which reads only the pieces of before. Bytes that are missing or differ raise (`blobs.Missing`,
    `blobs.Damaged`, `blobs.NotConfigured`), counted and never answered as an absent piece."""
    found = connection.execute(
        "SELECT ct, sha256, size, place FROM hub.context_chunk WHERE object_id = %s AND chunk_index = %s",
        (object_id, index),
    ).fetchone()
    if found is None:
        return None
    try:
        if found[3] == blobs.COLUMN:
            return blobs.checked(bytes(found[0]), bytes(found[1]), found[2])
        if blob is None:
            raise blobs.NotConfigured(f"{blobs.VARIABLE} is not set")
        return blobs.checked(blob.get(blobs.CONTEXT.name, str(object_id), index), bytes(found[1]), found[2])
    except blobs.StoreError:
        blobs.FIGURES.add(blobs.CONTEXT.name, "read_failures")
        LOG.error("contexts.store read_failed object=%s piece=%d place=%s", object_id, index, found[3])
        raise


def _chunk(connection: Connection, blob: blobs.Store | None, object_id: UUID, index: int) -> dict[str, Any]:
    data = piece_bytes(connection, blob, object_id, index)
    if data is None:
        raise HubError("not_found")
    return {"ct": b64u_encode(data)}


def get_chunk(
    connection: Connection, view: DeviceView, object_id: UUID, index: int, blob: blobs.Store | None
) -> dict[str, Any]:
    """`{ct}` of one chunk of a complete checkpoint of an assigned workgroup."""
    _complete(connection, view, object_id)
    return _chunk(connection, blob, object_id, index)


def _log(connection: Connection, task_id: UUID, object_id: UUID) -> tuple[Any, ...]:
    row = connection.execute(_OBJECT, (object_id,)).fetchone()
    if row is None or row[5] != "complete" or row[14] != "log" or row[2] != task_id:
        raise HubError("not_found")
    return cast(tuple[Any, ...], row)


def task_log(connection: Connection, task_id: UUID, object_id: UUID) -> dict[str, Any]:
    """`{manifest, sig, created_at, completed_at}` of a complete log of the task (the route checks `task:read`)."""
    return _described(_log(connection, task_id, object_id))


def task_log_chunk(
    connection: Connection, task_id: UUID, object_id: UUID, index: int, blob: blobs.Store | None
) -> dict[str, Any]:
    """`{ct}` of one chunk of a complete log of the task."""
    _log(connection, task_id, object_id)
    return _chunk(connection, blob, object_id, index)


def task_contexts(connection: Connection, task_id: UUID, limit: int) -> dict[str, Any]:
    """The complete checkpoints of a task, newest first (`GET /v1/tasks/{task}/contexts`)."""
    rows = connection.execute(
        "SELECT o.id, o.session_id, o.author_id, o.epoch, o.chunks, o.size, o.digest, o.created_at, o.completed_at"
        + _NEWEST_FIRST
        + " LIMIT %s",
        (task_id, limit),
    ).fetchall()
    return {
        "contexts": [
            {
                "object_id": str(row[0]),
                "session_id": str(row[1]),
                "author_id": str(row[2]),
                "epoch": row[3],
                "chunks": row[4],
                "size": row[5],
                "digest": row[6],
                "created_at": format_time(row[7]),
                "completed_at": format_time(row[8]),
            }
            for row in rows
        ]
    }


def newest(connection: Connection, task_id: str) -> dict[str, Any] | None:
    """`{object_id, session_id, created_at, size}` of the newest complete checkpoint of the task's main sessions."""
    row = connection.execute(
        "SELECT o.id, o.session_id, o.created_at, o.size" + _NEWEST_FIRST + " LIMIT 1", (task_id,)
    ).fetchone()
    if row is None:
        return None
    return {"object_id": str(row[0]), "session_id": str(row[1]), "created_at": format_time(row[2]), "size": row[3]}


def _link_row(row: tuple[Any, ...]) -> dict[str, Any]:
    """`pr_link_row` of `_LINK_COLUMNS`."""
    return {
        "epoch": row[0],
        "tag": row[1],
        "sealed": row[2],
        "task_id": str(row[3]),
        "session_id": None if row[4] is None else str(row[4]),
        "linked_by": None if row[5] is None else str(row[5]),
        "created_at": format_time(row[6]),
        "outcome": row[7],
        "outcome_at": None if row[8] is None else format_time(row[8]),
    }


def _find(connection: Connection, wg_id: UUID, epoch: int, tag: str, *, lock: bool = False) -> tuple[Any, ...] | None:
    return cast(
        tuple[Any, ...] | None,
        connection.execute(
            f"SELECT {_LINK_COLUMNS} FROM hub.pr_link WHERE wg_id = %s AND epoch = %s AND tag = %s"
            + (" FOR UPDATE" if lock else ""),
            (wg_id, epoch, tag),
        ).fetchone(),
    )


def _device_audit(
    connection: Connection,
    session: SessionRow,
    device: UUID,
    *,
    now: datetime,
    action: str,
    tag: str,
    epoch: int,
    **extra: DetailValue,
) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="device",
            actor_id=device,
            action=action,
            result="ok",
            org_id=session.org_id,
            wg_id=session.wg_id,
            task_id=session.task_id,
            session_id=session.session_id,
            device_id=device,
            target_kind="pr_link",
            target_id=tag,
            detail={"epoch": epoch, **extra},
        ),
    )


def complete_checkpoint(connection: Connection, task_id: str, object_id: str) -> dict[str, Any] | None:
    """The checkpoint `object_id` of the task in the form of `newest` while it is complete (a pinned checkpoint,
    ADR-087 section 3), None once it is gone."""
    row = connection.execute(
        "SELECT o.id, o.session_id, o.created_at, o.size FROM hub.context_object o WHERE o.task_id = %s AND o.id = %s"
        " AND o.state = 'complete' AND o.kind = 'context'",
        (task_id, object_id),
    ).fetchone()
    if row is None:
        return None
    return {"object_id": str(row[0]), "session_id": str(row[1]), "created_at": format_time(row[2]), "size": row[3]}


def mark_frame(connection: Connection, effects: Effects | None, task_id: UUID) -> None:
    """The `task` frame of a task after its links changed (module docstring); nothing without `effects` (a caller
    outside a request, e.g. the volume script); `mark_frames` of the one task."""
    mark_frames(connection, effects, [task_id])


def mark_frames(connection: Connection, effects: Effects | None, task_ids: Sequence[UUID]) -> None:
    """The `task` frames of tasks after their links changed (`mark_frame`), in the order given, with their rows read in
    one query (ADR-1191: a request that changes the links of many tasks, `agent_hub.tasks.completion.report`)."""
    if effects is None or not task_ids:
        return
    found = rows.tasks_json(connection, task_ids)
    for task_id in task_ids:
        row = found[UUID(str(task_id))]  # a link's task exists (foreign key)
        effects.org_frame(row["org_id"], "task", row)


def new_link(
    connection: Connection,
    session: SessionRow,
    device: UUID,
    *,
    epoch: int,
    tag: str,
    sealed: str | None,
    now: datetime,
    effects: Effects | None,
) -> bool:
    """Store a device's link of the session's task for a tag nothing links yet (`link_pr`, and the involvement of a
    task that works on a pull request without any link, `involvement.register`, ADR-608 amendment 2026-12-12); False
    when the tag is linked already, which this leaves as it is. A new link is audited `session.pr_linked {epoch}` and
    refreshes the task's attention record and its "no PR" mark (`effects`: their frames, sent by the caller)."""
    stored = connection.execute(
        "INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, session_id, sealed, created_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (wg_id, epoch, tag) DO NOTHING RETURNING task_id",
        (session.wg_id, epoch, tag, session.task_id, session.session_id, sealed, now),
    ).fetchone()
    if stored is None:
        return False
    _device_audit(connection, session, device, now=now, action=PR_LINKED, tag=tag, epoch=epoch)
    # an open pull request is an input of the attention record (rule 6, HOT-53)
    from agent_hub.attention import store as attention  # noqa: PLC0415 - the attention area reads this table

    attention.refresh(connection, session.task_id, now, effects or Effects())
    mark_frame(connection, effects, session.task_id)
    return True


def _moved(
    connection: Connection, session: SessionRow, device: UUID, before: UUID, *, epoch: int, tag: str, now: datetime
) -> None:
    """A link of the task `before` became the session's: audited `pr.linked {epoch, replaced: true}`. What another task
    was told is not this task's; after the audit (audit lock before the watch row, the lock order of the conflict
    watch's report)."""
    _device_audit(connection, session, device, now=now, action=LINKED, tag=tag, epoch=epoch, replaced=True)
    if str(before) != str(session.task_id):
        watch.forget_task(connection, session.wg_id, epoch, tag)


_OF_THE_OLD_PULL = (
    "EXISTS (SELECT 1 FROM hub.core_pull_task c, unnest(%(epochs)s::integer[], %(tags)s::text[]) AS o(epoch, tag)"
    " JOIN hub.pr_involvement a ON a.wg_id = %(wg)s AND a.epoch = o.epoch AND a.tag = o.tag"
    " JOIN hub.core_pull_task t ON t.id = a.id"
    " WHERE c.id = i.id AND a.session_id = i.session_id AND a.role = 'adopted' AND a.at > i.at"
    " AND t.pull_id <> c.pull_id)"
)
"""Whether the `created` row `i` is of an older pull request than the one the tags name now: its session later adopted
one of another ID of GitHub, in a repository made anew under the name (the rule of `_OPENED_BY_LINK`)."""
_ROLE_OF_HOLDER = (
    "EXISTS (SELECT 1 FROM unnest(%(epochs)s::integer[], %(tags)s::text[]) AS n(epoch, tag)"
    " JOIN hub.pr_involvement i ON i.wg_id = l.wg_id AND i.epoch = n.epoch AND i.tag = n.tag"
    " WHERE i.session_id = l.session_id AND {which})"
)
_CREATOR = f"i.role = 'created' AND NOT {_OF_THE_OLD_PULL}"
_NO_CREATOR = "i.role IN ('adopted', 'resolved_conflicts')"
_ADOPTED_LINK = (
    "SELECT l.task_id FROM hub.pr_link l WHERE l.wg_id = %(wg)s AND l.epoch = %(epoch)s AND l.tag = %(tag)s"
    " AND l.session_id <> %(session)s"
    f" AND {_ROLE_OF_HOLDER.format(which=_NO_CREATOR)} AND NOT {_ROLE_OF_HOLDER.format(which=_CREATOR)}"
)
"""The link of a tag while it is another session's that took the pull request over or only worked on it and did not
create it (`take_adopted`), by the keys of `hub.pr_link` and `pr_involvement_pull`. The holder's rows count under every
tag of the pull request the request names: its row keeps the tag of its time, its own link may carry that of a newer
key. Its creation of an older pull request under the same tags does not count (`_OF_THE_OLD_PULL`)."""


_OPENED_AS = (
    "SELECT i.role, i.created_at FROM unnest(%(epochs)s::integer[], %(tags)s::text[]) AS n(epoch, tag)"
    " JOIN hub.pr_involvement i ON i.wg_id = %(wg)s AND i.epoch = n.epoch AND i.tag = n.tag"
    " WHERE i.session_id = %(session)s AND (i.role = 'adopted'"
    f" OR (i.role = 'created' AND NOT {_OF_THE_OLD_PULL}))"
    " ORDER BY i.role = 'created' DESC, i.created_at DESC LIMIT 1"
)
"""How the session came to the pull request, by its own rows: as its creator where one says so, unless that one is of an
older pull request under the same tags (`_OF_THE_OLD_PULL`)."""
CREATOR_WAIT = timedelta(days=1)
"""How long the link of a session known only as an adopter waits for its row to change to `created` (`_awaited`): its
device may have decided since that the session opened the pull request, and says so with that row."""


def _asked(session: SessionRow, tags: Sequence[tuple[int, str]]) -> dict[str, Any]:
    """The parameters of `_ADOPTED_LINK` and `_OPENED_AS`: the session, the link's tag and all tags of `tags`."""
    return {
        "wg": session.wg_id,
        "epoch": tags[0][0],
        "tag": tags[0][1],
        "session": session.session_id,
        "epochs": [one[0] for one in tags],
        "tags": [one[1] for one in tags],
    }


def _awaited(connection: Connection, session: SessionRow, tags: Sequence[tuple[int, str]], now: datetime) -> bool:
    """Whether the link of the session meets one of a session that did not create the pull request (`_ADOPTED_LINK`)
    while its own row of the pull request may still come and say that it created it
    (contracts/changes/PR-LINK-CREATOR.md): there is none yet, or one that says adopted for less than
    `CREATOR_WAIT`."""
    asked = _asked(session, tags)
    if connection.execute(_ADOPTED_LINK, asked).fetchone() is None:
        return False
    row = connection.execute(_OPENED_AS, asked).fetchone()
    return row is None or (row[0] == "adopted" and row[1] > now - CREATOR_WAIT)


def created(connection: Connection, session: SessionRow, tags: Sequence[tuple[int, str]]) -> bool:
    """Whether a row of the session says that it created the pull request the tags name now, and no older one
    (`_OPENED_AS`)."""
    row = connection.execute(_OPENED_AS, _asked(session, tags)).fetchone()
    return row is not None and row[0] == "created"


_ADOPTED = (
    "SELECT 1 FROM unnest(%(epochs)s::integer[], %(tags)s::text[]) AS n(epoch, tag)"
    " JOIN hub.pr_involvement i ON i.wg_id = %(wg)s AND i.epoch = n.epoch AND i.tag = n.tag"
    " WHERE i.session_id = %(session)s AND i.role = 'adopted' LIMIT 1"
)


def adopted(connection: Connection, session: SessionRow, tags: Sequence[tuple[int, str]]) -> bool:
    """Whether a row of the session says that it adopted the pull request, whatever its other rows say."""
    return connection.execute(_ADOPTED, _asked(session, tags)).fetchone() is not None


def take_adopted(
    connection: Connection,
    session: SessionRow,
    device: UUID,
    *,
    tags: Sequence[tuple[int, str]],
    sealed: str | None,
    now: datetime,
    effects: Effects | None,
) -> bool:
    """Give the session that created a pull request the link an adoption or a `github.merge_base` of another session
    made before its registration came (`involvement.register`, role `created`, or its link after that row, `link_pr`):
    task, session and sealed body become the creator's, the link keeps its time and facts, and both tasks get their
    attention record and their `task` frame. `tags`: the tag of the link, then those of the same pull request under
    other epochs the request names. False where the tag's link is a person's, another creator's or of a session without
    a row that says how it came to the pull request: these stay. The link's stored state and the totals of both tasks
    follow with the next pass, also of a link that ended (`_told`). The caller holds the workgroup's lock of `same` and
    the link's row."""
    epoch, tag = tags[0]
    found = connection.execute(_ADOPTED_LINK, _asked(session, tags)).fetchone()
    if found is None:
        return False
    connection.execute(
        "UPDATE hub.pr_link SET task_id = %s, session_id = %s, sealed = %s"
        " WHERE wg_id = %s AND epoch = %s AND tag = %s",
        (session.task_id, session.session_id, sealed, session.wg_id, epoch, tag),
    )
    _moved(connection, session, device, found[0], epoch=epoch, tag=tag, now=now)
    from agent_hub.attention import store as attention  # noqa: PLC0415 - the attention area reads this table

    both = list(dict.fromkeys((session.task_id, found[0])))
    attention.refresh_all(connection, both, now, effects or Effects())
    mark_frames(connection, effects, both)
    _told(session, (epoch, tag), effects)
    return True


def _told(session: SessionRow, key: tuple[int, str], effects: Effects | None) -> None:
    """The next pass of the stored states works out the link `key`, whose task changed, after the commit: it looks for
    the links that go on by itself, and would reach one that ended only with its walk (`contexts.signals`)."""
    if effects is not None:
        effects.signal(LINKS_SIGNAL, task_id=session.task_id, wg_id=session.wg_id, epoch=key[0], tag=key[1])


def reseal(
    connection: Connection,
    session: SessionRow,
    device: UUID,
    *,
    epoch: int,
    tag: str,
    sealed: str,
    now: datetime,
    effects: Effects | None,
) -> bool:
    """Replace the body of the session's own link, audited `session.pr_resealed {epoch}`; False where the link is not
    the session's. For a pull request it adopted (`link_pr`, CI-02), and for one its row says it created although its
    link was sealed as adopted (`involvement.register`)."""
    stored = connection.execute(
        "UPDATE hub.pr_link SET sealed = %s WHERE wg_id = %s AND epoch = %s AND tag = %s AND session_id = %s"
        " RETURNING tag",
        (sealed, session.wg_id, epoch, tag, session.session_id),
    ).fetchone()
    if stored is None:
        return False
    _device_audit(connection, session, device, now=now, action=RESEALED, tag=tag, epoch=epoch)
    if effects is not None:  # the lists answer the body itself, no stored state of the link
        from agent_hub.contexts import linkstates  # noqa: PLC0415 - the job imports this area's readers

        linkstates.tell(connection, session.wg_id, effects)
    return True


def link_pr(
    connection: Connection,
    view: DeviceView,
    device: UUID,
    *,
    session_id: str,
    epoch: int,
    tag: str,
    sealed: str | None,
    now: datetime,
    effects: Effects | None = None,
    aliases: Sequence[tuple[int, str]] = (),
) -> bool:
    """Store the tag of a pull request the session created (module docstring); True for a replay. A subagent's pull
    request is the task's as well: the runner registers each one with the session that opened it. A new link refreshes
    the task's attention record and its "no PR" mark (`effects`: their frames, sent by the caller after the commit).
    `aliases`, the tags of the same pull request under the workgroup's other epochs the device holds, mark its links
    with the oldest one (`same.record`, contracts/changes/PR-LINK-SAME.md), for a new link and a replay alike."""
    session = own_session(connection, view, device, session_id, main=False)
    known = connection.execute(
        "SELECT 1 FROM hub.scope_epoch WHERE scope = 'wg' AND scope_id = %s AND epoch = %s", (session.wg_id, epoch)
    ).fetchone()
    if known is None:
        raise _invalid("/epoch")
    places = [(epoch, tag), *aliases]
    # the rows of the pull request's links are locked before the audit lock of the link's own audit (the lock order of
    # the link writers, `watch._reread`); after it only rows this request holds are marked: its own link (`same.join`:
    # the row the insert, or `_link_pr`'s lock before its audit, holds) and the links `same.marked` or `same.group`
    # locked (`same.settle`); the `pr.same` rows are appended last, one per link whose mark the request changed in the
    # end (`same.net`)
    # without `aliases` the link's own group is locked too (`same.group`): replacing a person's link gives it the time
    # of now, so the oldest of the held links is chosen again afterwards (`same.settle`, the invariant of `same`)
    found = (
        same.marked(connection, session.wg_id, places)
        if aliases
        else same.group(connection, session.wg_id, (epoch, tag))
    )
    tags = found.every(places)
    replayed = _link_pr(connection, session, device, tags=tags, sealed=sealed, now=now, effects=effects)
    same.join(connection, session.wg_id, (epoch, tag), found)
    same.settle(connection, session.wg_id, found.held | {(epoch, tag)})
    changes = same.net(connection, session.wg_id, found, found.held | {(epoch, tag)})
    if changes:
        actor = same.Actor("device", device, session.org_id, session_id=session.session_id, device_id=device)
        same.audit(connection, session.wg_id, actor, changes, now=now)
        if replayed and effects is not None:  # no new link, but fewer rows and other figures: the pass begins
            effects.signal(LINKS_SIGNAL, task_id=session.task_id)
    return replayed


def _link_pr(
    connection: Connection,
    session: SessionRow,
    device: UUID,
    *,
    tags: Sequence[tuple[int, str]],
    sealed: str | None,
    now: datetime,
    effects: Effects | None,
) -> bool:
    """`link_pr` of a checked session and epoch: the link of the first of `tags`, without the marks of its aliases; the
    others are all tags of the pull request the request names or holds (`same.Recorded.every`). A link of another
    session that did not create the pull request (`_ADOPTED_LINK`) becomes the session's where its row says it created
    it; while that row may still come the link is `not_found`, which every runner asks again, and never `id_conflict`,
    which an older one takes for final (contracts/changes/PR-LINK-CREATOR.md)."""
    epoch, tag = tags[0]
    if new_link(connection, session, device, epoch=epoch, tag=tag, sealed=sealed, now=now, effects=effects):
        return False
    found = cast(tuple[Any, ...], _find(connection, session.wg_id, epoch, tag, lock=True))
    if found[5] is not None:
        connection.execute(
            "UPDATE hub.pr_link SET task_id = %s, session_id = %s, linked_by = NULL, sealed = %s, created_at = %s"
            " WHERE wg_id = %s AND epoch = %s AND tag = %s",
            (session.task_id, session.session_id, sealed, now, session.wg_id, epoch, tag),
        )
        _moved(connection, session, device, found[3], epoch=epoch, tag=tag, now=now)
        from agent_hub.attention import store as attention  # noqa: PLC0415 - the attention area reads this table

        attention.refresh(connection, session.task_id, now, effects or Effects())
        for task_id in dict.fromkeys((session.task_id, found[3])):  # the person's task may have lost its link
            mark_frame(connection, effects, task_id)
        _told(session, (epoch, tag), effects)
        return False
    if found[4] != session.session_id:
        connection.execute(NO_JIT)  # the estimates of the reads below grow with the tags
        if _awaited(connection, session, tags, now):
            raise HubError("not_found")
        if created(connection, session, tags) and take_adopted(
            connection, session, device, tags=tags, sealed=sealed, now=now, effects=effects
        ):
            return False
        if found[3] != session.task_id:
            raise HubError("id_conflict")
    elif sealed is not None and found[2] != sealed:
        # the same session of this device seals its link again (a pull request it adopted, CI-02): only the body
        reseal(connection, session, device, epoch=epoch, tag=tag, sealed=sealed, now=now, effects=effects)
        return True
    recorder.unchanged()
    return True


def pr_link(connection: Connection, wg_id: UUID, epoch: int, tag: str) -> dict[str, Any]:
    """`{task_id, session_id, linked_by, sealed, created_at, outcome, outcome_at}` of a tag, `404 not_found` for an
    unknown one."""
    found = tag_link(connection, wg_id, epoch, tag)
    if found is None:
        raise HubError("not_found")
    return found


def tag_link(connection: Connection, wg_id: UUID, epoch: int, tag: str) -> dict[str, Any] | None:
    """The `pr_link_row` of a tag without its epoch and tag (the form of `pr_link` and of the involvement read's
    `link`), None for an unknown one."""
    row = _find(connection, wg_id, epoch, tag)
    if row is None:
        return None
    found = _link_row(row)
    del found["epoch"], found["tag"]
    return found


_TAG_LINKS = (
    f"SELECT p.wg_id, {', '.join('l.' + column for column in _LINK_COLUMNS.split(', '))}"
    " FROM unnest(%s::uuid[], %s::integer[], %s::text[]) AS p(wg_id, epoch, tag)"
    " JOIN hub.pr_link l ON l.wg_id = p.wg_id AND l.epoch = p.epoch AND l.tag = p.tag"
)
"""The link of every named place `(wg_id, epoch, tag)` that has one, by the primary key of `pr_link`."""


def tag_links(
    connection: Connection, places: list[tuple[UUID, int, str]]
) -> dict[tuple[UUID, int, str], dict[str, Any]]:
    """`tag_link` of every place that has a link, in one statement (`_TAG_LINKS`); a place without one is left out, and
    no place answers `{}` (the statement finds no row)."""
    rows = connection.execute(
        _TAG_LINKS, ([place[0] for place in places], [place[1] for place in places], [place[2] for place in places])
    ).fetchall()
    found: dict[tuple[UUID, int, str], dict[str, Any]] = {}
    for row in rows:
        link = _link_row(row[1:])
        found[(UUID(str(row[0])), int(row[1]), str(row[2]))] = link
        del link["epoch"], link["tag"]
    return found


def device_pr_link(connection: Connection, view: DeviceView, wg_id: UUID, epoch: int, tag: str) -> dict[str, Any]:
    """`pr_link` for a device assigned to the workgroup (`device:wg`); a workgroup the device is not assigned to names
    nothing (`404 not_found`), so the answer never tells whether a tag exists there. The CI area of a runner reads it to
    learn which task and session created a pull request on another device (spec 16 section 18.6); `opened_as` says how
    the link's session came to the pull request (`_OPENED_BY_LINK`; null without such a row and for a person's link),
    and `opened_as_by_id`, always true, that GitHub's IDs were regarded for it: a hub of before says the first only."""
    if not view.reads_wg(wg_id):
        raise HubError("not_found")
    found = pr_link(connection, wg_id, epoch, tag)
    row = None
    if found["session_id"] is not None:
        row = connection.execute(_OPENED_BY_LINK, {"wg": wg_id, "epoch": epoch, "tag": tag}).fetchone()
    return {**found, "opened_as": None if row is None else row[0], "opened_as_by_id": True}


_OPENED_BY_LINK = (
    "WITH said AS MATERIALIZED (SELECT i.role, i.at, t.pull_id"
    f" FROM hub.pr_link l JOIN hub.pr_link m ON {same.members('m', 'l')}"
    " JOIN hub.pr_involvement i ON i.wg_id = m.wg_id AND i.epoch = m.epoch AND i.tag = m.tag"
    " LEFT JOIN hub.core_pull_task t ON t.id = i.id"
    " WHERE l.wg_id = %(wg)s AND l.epoch = %(epoch)s AND l.tag = %(tag)s AND i.session_id = l.session_id"
    " AND i.role IN ('created', 'adopted', 'resolved_conflicts'))"
    " SELECT CASE s.role WHEN 'resolved_conflicts' THEN 'worked' ELSE s.role END FROM said s"
    " WHERE s.role <> 'created' OR NOT EXISTS (SELECT 1 FROM said a"
    " WHERE a.role = 'adopted' AND a.at > s.at AND a.pull_id <> s.pull_id)"
    " ORDER BY s.role = 'created' DESC, s.role = 'adopted' DESC LIMIT 1"
)
"""How the session of a link came to its pull request, by its own rows of the roles that link a pull request
(`involvement.LINKING`) under every link of it (`same.members`: a row keeps the tag of the key it was registered under):
`created` where one says so, else `adopted`, else `worked`. A tag names a repository and a number, so the pull request
of a repository made anew under the name has the tags of the old one: a creation counts no more where the session later
adopted a pull request of another ID of GitHub, as far as the hub keeps both (`hub.core_pull_task.pull_id`, whose row
has the ID of the involvement row, by its primary key)."""


def _cursor(at: datetime, epoch: int, tag: str, sort: str = NEWEST, rank: int = 0, *, task: UUID | None = None) -> str:
    """The opaque position of a row: its time in microseconds since the Unix epoch, its epoch and its tag; in another
    order than newest first also that order and the `task` whose list it is of, and its stored rank in the order
    `need`."""
    place: dict[str, Any] = {"at": (at - _EPOCH) // timedelta(microseconds=1), "epoch": epoch, "tag": tag}
    if sort != NEWEST:
        place["sort"] = sort
        if task is not None:
            place["task"] = str(task)
    if sort == NEED:
        place["rank"] = rank
    return b64u_encode(canonical(place))


Place = tuple[datetime, int, str, int]
"""A position in a list: `created_at`, epoch, tag and, in the order `need`, the rank (0 in the others)."""


def _place(text: str, sort: str, task: UUID | None) -> Place:
    """The position of a cursor `_cursor` made for the order `sort` and the list of `task`; anything else, also a cursor
    of another order, is `400 request_invalid` at `/cursor`."""
    found: Place | None = None
    try:
        data = json.loads(b64u_decode(text))
        at, epoch, tag = _EPOCH + timedelta(microseconds=data["at"]), data["epoch"], data["tag"]
        rank = data["rank"] if sort == NEED else 0
        whole = type(epoch) is int and type(tag) is str and type(rank) is int
        if whole and _cursor(at, epoch, tag, sort, rank, task=task) == text:
            found = (at, epoch, tag, rank)
    except (CryptoError, ValueError, TypeError, KeyError, OverflowError):
        found = None
    if found is None:
        raise _invalid("/cursor")
    return found


def responsible_sql(link: str = "pr_link") -> str:
    """The responsible person of the link `link` as an SQL expression (contracts/changes/PR-STALE-BY-PERSON.md): the
    person a member set for the link by hand, else the responsible person of its task
    (`agent_hub.tasks.people.PERSON_SQL`: its person, else who opened it, an agent read as its user) - the one rule of
    the hub, for the stored row (`agent_hub.contexts.linkstates`), a row's `person_id` and the answer of a change of the
    link's person. A link's task always exists (`pr_link.task_id` is a foreign key) and has an owner, so the value
    is never null. One lookup of the task's primary key (and of an agent's) per row."""
    from agent_hub.tasks.people import PERSON_SQL  # noqa: PLC0415 - the task area imports this area's readers

    return f"(SELECT coalesce({link}.assignee_id, {PERSON_SQL}) FROM hub.task t WHERE t.id = {link}.task_id)"


NO_JIT = "SET LOCAL jit = off"
"""Run before the statements of a list and of the job `contexts.link_states`, in their transaction (`SET LOCAL` ends
with it): compiling a statement takes longer than any of them runs (ADR-1191)."""


@dataclass(frozen=True)
class Choice:
    """Which links of a workgroup a list holds and in which order (contracts/changes/PULLS-LINK-STATES.md): `state` one
    of `LISTED` (None: every link), `sort` one of `SORTS`, and the filters `kept` (`KEPT`), `auto` (`AUTO`), `reason`
    (`REASONS`), the responsible person `person` and the age `older` (`agent_hub.pulls.age.AGES`)."""

    state: str | None = None
    sort: str = NEWEST
    kept: str | None = None
    auto: str | None = None
    reason: str | None = None
    person: UUID | None = None
    older: str | None = None

    @property
    def scope(self) -> tuple[UUID, int]:
        """The person and the age bound in hours of the figures of this list."""
        return self.person or NOBODY, age.hours(self.older) or 0

    @property
    def figure(self) -> str | None:
        """The stored figure that counts exactly this list within `scope`; None where none is stored."""
        chosen = [value for value in (self.kept, self.auto, self.reason) if value is not None]
        if len(chosen) > 1:
            return None
        if self.kept == "unknown":
            return UNREAD
        return chosen[0] if chosen else self.state


EVERY = Choice()
"""Every link, newest first."""
_LISTED_WHERE = {
    "open": "s.counted AND s.state = 'open'",
    "unknown": "s.counted AND s.state = 'unknown'",
    "obligation": "s.obligated",
}
"""The stored rows of each list of a workgroup, by the partial indexes of `hub.pr_link_state`."""
_STATE_ORDER = {
    NEWEST: ' ORDER BY s.opened_at DESC, s.epoch DESC, s.tag COLLATE "C" DESC',
    OLDEST: ' ORDER BY s.opened_at, s.epoch, s.tag COLLATE "C"',
    NEED: ' ORDER BY s.rank, s.opened_at DESC, s.epoch DESC, s.tag COLLATE "C" DESC',
}
_POSITION = '(s.opened_at, s.epoch, s.tag COLLATE "C")'
_OF_LINK = "s.wg_id = {link}.wg_id AND s.epoch = {link}.epoch AND s.tag = {link}.tag"


def _listed(connection: Connection, wg_id: UUID, choice: Choice, place: Place | None, limit: int) -> list[Any]:
    """The first `limit` stored rows of a workgroup's list after `place`, each with its link: `_LINK_COLUMNS` with the
    opening of the pull request as its time, the assignee and the rank."""
    where, params = f"s.wg_id = %s AND {_LISTED_WHERE[cast(str, choice.state)]}", [cast(object, wg_id)]
    if choice.kept == "untold":
        where += " AND s.untold"
    values = (
        ("s.kept = %s", None if choice.kept == "untold" else choice.kept),
        ("s.auto = %s", choice.auto),
        ("s.reason = %s", choice.reason),
        ("s.person_id = %s", choice.person),
        ("s.age_hours >= %s", age.hours(choice.older)),
    )
    for condition, value in values:
        if value is not None:
            where, params = f"{where} AND {condition}", [*params, value]
    if place is not None:
        beyond = f"{_POSITION} {'>' if choice.sort == OLDEST else '<'} (%s, %s, %s)"
        if choice.sort == NEED:
            where, params = f"{where} AND s.rank >= %s AND (s.rank > %s OR {beyond})", [*params, place[3], place[3]]
        else:
            where = f"{where} AND {beyond}"
        params = [*params, *place[:3]]
    order = _STATE_ORDER[choice.sort]
    return connection.execute(
        "SELECT l.epoch, l.tag, l.sealed, l.task_id, l.session_id, l.linked_by, s.opened_at, l.outcome, l.outcome_at,"
        f" l.assignee_id, s.rank FROM (SELECT * FROM hub.pr_link_state s WHERE {where}{order} LIMIT %s) s"
        f" JOIN hub.pr_link l ON {_OF_LINK.format(link='l')}{order}",
        (*params, limit),
    ).fetchall()


def _linked(
    connection: Connection, wg_id: UUID, choice: Choice, task_id: UUID | None, *, place: Place | None, limit: int
) -> list[Any]:
    """The first `limit` links of a workgroup or of one of its tasks after `place`, by the time of the link newest first
    or, with the order `oldest`, the other way round, in the columns of `_listed`."""
    where, params = "wg_id = %s", [cast(object, wg_id)]
    if task_id is not None:
        # the task's own links, and the links of closed tasks it is the watching task of (ADR-608, "Adopted links") as
        # the job stored them, by which the list's total counts (`linkstates._TOTALS`); the workgroup is compared with
        # the links, not a condition of its own, so the index of the watching task finds the few rows (ADR-1191)
        where += (
            " AND (task_id = %s OR (wg_id, epoch, tag) IN"
            " (SELECT w.wg_id, w.epoch, w.tag FROM hub.pr_link_state w WHERE w.watcher_id = %s))"
        )
        params = [*params, task_id, task_id]
    if choice.state is not None:
        # a task's list keeps each of its links, not the counted one alone
        kept = "s.obligated" if choice.state == "obligation" else f"s.state = '{choice.state}'"
        where += f" AND EXISTS (SELECT 1 FROM hub.pr_link_state s WHERE {_OF_LINK.format(link='pr_link')} AND {kept})"
    if place is not None:
        side = ">" if choice.sort == OLDEST else "<"
        where, params = f'{where} AND (created_at, epoch, tag COLLATE "C") {side} (%s, %s, %s)', [*params, *place[:3]]
    return connection.execute(
        f"SELECT {_LINK_COLUMNS}, assignee_id, 0 FROM hub.pr_link WHERE {where}{_LINK_ORDER[choice.sort]} LIMIT %s",
        (*params, limit),
    ).fetchall()


_AGE_NAMES = {hours: name for name, hours in age.AGES.items()}
_STATES = (
    "SELECT s.epoch, s.tag, s.state, s.reason, s.opened_at, s.opened_known, s.age_hours, s.stale, s.shown, s.person_id"
    " FROM hub.pr_link_state s WHERE s.wg_id = %s AND (s.epoch, s.tag) IN (SELECT * FROM unnest(%s::int[], %s::text[]))"
)
_NOT_SHOWN = {"watch": None, "untold": None, "obligation": None}


def states(
    connection: Connection, wg_id: UUID, keys: list[tuple[int, str]], *, by_person: bool = False
) -> dict[tuple[int, str], dict[str, Any]]:
    """What the job `contexts.link_states` stored of each link `(epoch, tag)` of the workgroup, as a row shows it
    (contracts/changes/PULLS-LINK-STATES.md): `state`, `state_reason`, `opened_at`, `opened_known`, `age`, `stale`,
    `watch`, `untold`, `auto_merge` and `obligation`, with `by_person` also `person_id`. Nothing is worked out or
    compared with a clock. A link the job has not looked at yet has no `auto_merge` and no `person_id`, and `watch`,
    `untold` and `obligation` are null."""
    found = connection.execute(_STATES, (wg_id, [key[0] for key in keys], [key[1] for key in keys])).fetchall()
    return {
        (row[0], row[1]): {
            "state": row[2],
            "state_reason": row[3],
            "opened_at": format_time(row[4]),
            "opened_known": row[5],
            "age": _AGE_NAMES.get(row[6]),
            "stale": row[7],
            **(row[8] or _NOT_SHOWN),
            **({"person_id": str(row[9])} if by_person and row[9] is not None else {}),
        }
        for row in found
    }


def _items(
    connection: Connection, wg_id: UUID, rows: list[Any], *, task_id: UUID | None, by_person: bool
) -> list[dict[str, Any]]:
    """The `pr_link_row` of each row of a page with what the job stored of it (`states`), read for the page's keys
    only."""
    keys = [(row[0], row[1]) for row in rows]
    stored = states(connection, wg_id, keys, by_person=by_person)
    return [
        {
            **_link_row(row),
            **stored[key],
            "assignee_id": None if row[9] is None else str(row[9]),
            **({} if task_id is None or row[3] == task_id else {"watching_task_id": str(task_id)}),
        }
        for key, row in zip(keys, rows, strict=True)
    ]


_FIGURES = "SELECT figure, links FROM hub.pr_link_figure WHERE wg_id = %s AND person_id = %s AND age_hours = %s"
STALE_HOURS = 24
"""A pull request open for longer than this is `stale`: an open pull request should not be older than a day (the owner's
order of 2026-12-14)."""


def _figures(connection: Connection, wg_id: UUID, person: UUID, hours: int) -> dict[str, int]:
    return dict(connection.execute(_FIGURES, (wg_id, person, hours)).fetchall())


def counts(connection: Connection, wg_id: UUID, choice: Choice) -> dict[str, Any]:
    """`counts` of a workgroup's open list for its person and age: the stored figures as they stand
    (`agent_hub.contexts.linkstates`); a figure without a row counts no link."""
    person, hours = choice.scope
    found = _figures(connection, wg_id, person, hours)
    older = found if hours >= STALE_HOURS else _figures(connection, wg_id, person, STALE_HOURS)
    return {
        **{name: found.get(name, 0) for name in ("open", "conflict", "untold", "waiting")},
        "stale": older.get("open", 0),
        "unknown": found.get("unknown", 0),
        "unknown_reasons": {reason: found.get(reason, 0) for reason in REASONS},
        "obligation": found.get("obligation", 0),
    }


_PEOPLE = (
    "SELECT person_id, links FROM hub.pr_link_figure WHERE wg_id = %(wg)s AND age_hours = %(hours)s"
    f" AND figure = 'open' AND links > 0 AND person_id <> '{NOBODY}'"
)


def _people_of(connection: Connection, wg_id: UUID, choice: Choice, hours: int, limit: int) -> tuple[list[Any], int]:
    """The first `limit` persons with an open pull request older than `hours`, the most first, then by the person's ID,
    and the stored number of them all."""
    params = {"wg": wg_id, "hours": hours, "limit": limit, "person": choice.person}
    own = "" if choice.person is None else " AND person_id = %(person)s"
    rows = connection.execute(f"{_PEOPLE}{own} ORDER BY links DESC, person_id LIMIT %(limit)s", params).fetchall()
    return rows, _figures(connection, wg_id, choice.person or NOBODY, hours).get(PEOPLE, 0)


def people(connection: Connection, wg_id: UUID, choice: Choice, *, limit: int | None, open_too: bool) -> dict[str, Any]:
    """The open pull requests per responsible person on the first page of a workgroup's open list, from the stored
    figures: `stale_people` (contracts/changes/PR-STALE-BY-PERSON.md) and, with `open_too`, `open_people`
    (PULLS-ONE-PAGE.md). With `limit` (the query `people`) only the first persons of each with the number of persons in
    all, and each person of `open_people` also carries `stale`: the first persons of the two lists need not be the
    same."""
    hours = choice.scope[1]
    stale_hours, most = max(hours, STALE_HOURS), limit or PEOPLE_LISTED
    stale, stale_all = _people_of(connection, wg_id, choice, stale_hours, most)
    answer: dict[str, Any] = {"stale_people": [{"person_id": str(row[0]), "count": row[1]} for row in stale]}
    if limit is not None:
        answer["stale_people_total"] = stale_all
    if not open_too:
        return answer
    opened, opened_all = _people_of(connection, wg_id, choice, hours, most)
    answer["open_people"] = [{"person_id": str(row[0]), "count": row[1]} for row in opened]
    if limit is not None:
        params = {"wg": wg_id, "hours": stale_hours, "persons": [row[0] for row in opened]}
        old = dict(connection.execute(f"{_PEOPLE} AND person_id = ANY(%(persons)s)", params).fetchall())
        for entry, row in zip(answer["open_people"], opened, strict=True):
            entry["stale"] = old.get(row[0], 0)
        answer["open_people_total"] = opened_all
    return answer


def list_links(
    connection: Connection,
    wg_id: UUID,
    *,
    task_id: UUID | None,
    cursor: str | None,
    limit: int,
    choice: Choice = EVERY,
    by_person: bool = False,
    open_people_too: bool = False,
    total: bool = False,
    first_people: int | None = None,
) -> dict[str, Any]:
    """`{items: [pr_link_row], next_cursor, titles}` of a workgroup or of one of its tasks (module docstring).

    A workgroup's list with a `state` (`choice`, contracts/changes/PULLS-LINK-STATES.md) selects and sorts the rows the
    job `contexts.link_states` stored: `open` and `unknown` hold the counted link of each pull request, `obligation`
    every link whose merge left an obligation open (ADR-1153); by default newest first by the opening of the pull
    request, which is also each row's `created_at` there. Nothing is worked out or counted here (KONZEPT E-101). Every
    other list keeps the links newest first by their own time, that of a task with `sort` also oldest first
    (contracts/changes/LISTS-VIEWS-TIMES.md); a task's list also holds the links of closed tasks that
    the task is the watching task of (ADR-608, "Adopted links"; the stored `watcher_id`), each marked
    `watching_task_id`: its body stays bound to the task that opened it.

    The first page of a workgroup's open list also carries `counts` and, with `by_person` (the feature
    `pulls_stale_by_person`, which adds the stored `person_id` to every row), `stale_people` and with `open_people_too`
    (the feature `pulls_one_page`) `open_people`, at most `first_people` persons each. With `total` the first page of
    any list says how many links it holds, unless no figure with exactly its filters is stored (`_total`). The
    caller reads from one snapshot, so the rows and the figures agree."""
    place = None if cursor is None else _place(cursor, choice.sort, task_id)
    of_workgroup = task_id is None and choice.state is not None
    connection.execute(NO_JIT)
    if of_workgroup:
        rows = _listed(connection, wg_id, choice, place, limit + 1)
    else:
        rows = _linked(connection, wg_id, choice, task_id, place=place, limit=limit + 1)
    page = rows[:limit]
    last = page[-1] if len(rows) > limit else None
    after = None if last is None else _cursor(last[6], last[0], last[1], choice.sort, last[10], task=task_id)
    answer: dict[str, Any] = {
        "items": _items(connection, wg_id, page, task_id=task_id, by_person=by_person),
        "next_cursor": after,
        "titles": titles(connection, wg_id, list(dict.fromkeys(row[3] for row in page))),
    }
    if cursor is not None:
        return answer
    if of_workgroup and choice.state == "open":
        answer["counts"] = counts(connection, wg_id, choice)
        if by_person:
            answer.update(people(connection, wg_id, choice, limit=first_people, open_too=open_people_too))
    if total and (stored := _total(connection, wg_id, choice, task_id)) is not None:
        answer["total"] = stored  # absent without a stored one: a web client of before takes null for a broken answer
    return answer


_TASK_TOTAL = (
    "SELECT f.links FROM hub.pr_link_task_total f JOIN hub.task t ON t.id = f.task_id"
    " WHERE f.task_id = %s AND t.wg_id = %s"
)


def _total(connection: Connection, wg_id: UUID, choice: Choice, task_id: UUID | None) -> int | None:
    """The stored number of links of a list: the figure with exactly its filters (`Choice.figure`), for the list of a
    task without a `state` its stored total; None for every other list and for a task without a stored total. The task
    is one of the caller's workgroup: of another one the answer is the one of a task that does not exist."""
    if task_id is not None:
        if choice.state is not None:
            return None
        found = connection.execute(_TASK_TOTAL, (task_id, wg_id)).fetchone()
        return None if found is None else cast(int, found[0])
    if choice.state is None or choice.figure is None:
        return None
    return _figures(connection, wg_id, *choice.scope).get(choice.figure, 0)


_TITLES = (
    "SELECT t.id, e.scope_seq, e.received_at, e.header_text, e.ct, e.sig FROM hub.task t"
    " LEFT JOIN LATERAL (SELECT scope_seq, received_at, header_text, ct, sig FROM hub.event"
    " WHERE task_id = t.id AND scope_id = t.wg_id AND kind = 'task.meta' ORDER BY scope_seq DESC LIMIT 1) e ON true"
    " WHERE t.id = ANY(%s) AND t.wg_id = %s"
)


def titles(connection: Connection, wg_id: UUID, tasks: list[UUID]) -> dict[str, Any]:
    """`titles` of the list (PR-LIST-OPEN): per task of the page its newest `task.meta` event exactly as stored, null
    without one - a client names the listed tasks from these instead of reading every title event of the workgroup.
    One indexed query (`event (task_id, scope_seq)`); the hub never reads the title."""
    if not tasks:
        return {}
    rows = connection.execute(_TITLES, (tasks, wg_id)).fetchall()
    return {str(row[0]): None if row[1] is None else stored_json(row[1:6]) for row in rows}


def _user_audit(
    connection: Connection,
    user: UUID,
    wg: tuple[UUID, UUID],
    *,
    now: datetime,
    action: str,
    row: tuple[Any, ...],
    **extra: DetailValue,
) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=action,
            result="ok",
            org_id=wg[0],
            wg_id=wg[1],
            task_id=row[3],
            target_kind="pr_link",
            target_id=row[1],
            detail={"epoch": row[0], **extra},
        ),
    )


def _org_of(connection: Connection, wg_id: UUID) -> UUID:
    return cast(tuple[UUID], connection.execute("SELECT org_id FROM hub.wg WHERE id = %s", (wg_id,)).fetchone())[0]


org_of = _org_of
"""The organization of a workgroup (the route of `same`)."""


def link_by_user(
    connection: Connection,
    user: UUID,
    wg_id: UUID,
    *,
    epoch: int,
    tag: str,
    sealed: str,
    task_id: str,
    now: datetime,
    effects: Effects | None = None,
    by_person: bool = False,
    online_seconds: int = 0,
) -> tuple[bool, dict[str, Any]]:
    """A person links a pull request to a task (module docstring): `(created, pr_link_row)`; with `by_person` (the
    feature `pulls_stale_by_person`) the row also carries the link's responsible person (`person_id`), as a row of the
    list does, so a client shows the new link with the hub's person at once. The new link's state, the figures and the
    total of its task's list are stored in this transaction (`linkstates.renew`, `online_seconds` its device presence),
    so the next read holds it."""
    created, row = _link(
        connection,
        user,
        wg_id,
        epoch=epoch,
        tag=tag,
        sealed=sealed,
        task_id=task_id,
        now=now,
        effects=effects,
        online_seconds=online_seconds,
    )
    if by_person:
        row["person_id"] = _person_of(connection, wg_id, epoch, tag)
    return created, row


def _person_of(connection: Connection, wg_id: UUID, epoch: int, tag: str) -> str:
    """The responsible person of a stored link now (`responsible_sql`)."""
    found = connection.execute(
        f"SELECT {responsible_sql()} FROM hub.pr_link WHERE wg_id = %s AND epoch = %s AND tag = %s",
        (wg_id, epoch, tag),
    ).fetchone()
    return str(cast(tuple[UUID], found)[0])


def _link(
    connection: Connection,
    user: UUID,
    wg_id: UUID,
    *,
    epoch: int,
    tag: str,
    sealed: str,
    task_id: str,
    now: datetime,
    effects: Effects | None,
    online_seconds: int,
) -> tuple[bool, dict[str, Any]]:
    """`link_by_user` without the person."""
    from agent_hub.contexts import linkstates  # noqa: PLC0415 - the job imports this area's readers

    task = connection.execute("SELECT wg_id FROM hub.task WHERE id = %s", (task_id,)).fetchone()
    if task is None or task[0] != wg_id:
        raise _invalid("/task_id")
    current = cast(
        tuple[int | None],
        connection.execute(
            "SELECT max(epoch) FROM hub.scope_epoch WHERE scope = 'wg' AND scope_id = %s", (wg_id,)
        ).fetchone(),
    )
    if current[0] != epoch:
        raise HubError("epoch_stale")
    stored = connection.execute(
        f"INSERT INTO hub.pr_link (wg_id, epoch, tag, task_id, linked_by, sealed, created_at)"
        f" VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (wg_id, epoch, tag) DO NOTHING RETURNING {_LINK_COLUMNS}",
        (wg_id, epoch, tag, task_id, user, sealed, now),
    ).fetchone()
    if stored is None:
        recorder.unchanged()
        return False, _link_row(cast(tuple[Any, ...], _find(connection, wg_id, epoch, tag)))
    linkstates.hold(connection, wg_id)
    linkstates.renew(connection, wg_id, [(epoch, tag)], now=now, online=online_seconds)
    if effects is not None:
        linkstates.tell(connection, wg_id, effects)
    _user_audit(
        connection, user, (_org_of(connection, wg_id), wg_id), now=now, action=LINKED, row=stored, replaced=False
    )
    mark_frame(connection, effects, stored[3])
    return True, _link_row(stored)


def unlink(
    connection: Connection,
    user: UUID,
    wg_id: UUID,
    *,
    epoch: int,
    tag: str,
    now: datetime,
    effects: Effects | None = None,
    online_seconds: int = 0,
) -> None:
    """Remove a person's link (module docstring). Its stored state goes with it, so the states of the other links of its
    pull request - one of them is the counted link now -, the workgroup's figures and the total of the task's list are
    stored anew in this transaction (`linkstates.renew`): no request sees a figure that still counts the link, and none
    misses a pull request that has a link left."""
    from agent_hub.contexts import linkstates  # noqa: PLC0415 - the job imports this area's readers

    # the link and the links marked with it are locked in one statement, in the key order of `same.record`, before the
    # audit lock (contracts/changes/PR-LINK-SAME.md)
    marked = same.hold(connection, wg_id, (epoch, tag))
    row = _find(connection, wg_id, epoch, tag, lock=True)
    if row is None:
        raise HubError("not_found")
    if row[5] is None:
        raise HubError("id_conflict")
    # the links marked with this one take the oldest of them as their counted link
    moved = same.detach(connection, wg_id, marked)
    linkstates.hold(connection, wg_id)
    stood = connection.execute(
        "SELECT s.watcher_id, l.same_epoch, l.same_tag FROM hub.pr_link l LEFT JOIN hub.pr_link_state s"
        " ON s.wg_id = l.wg_id AND s.epoch = l.epoch AND s.tag = l.tag"
        " WHERE l.wg_id = %s AND l.epoch = %s AND l.tag = %s",
        (wg_id, epoch, tag),
    ).fetchone()
    watcher, *root = cast(tuple[Any, Any, Any], stood)  # there: `_find` found the link
    connection.execute("DELETE FROM hub.pr_link WHERE wg_id = %s AND epoch = %s AND tag = %s", (wg_id, epoch, tag))
    # one link that is left names its whole pull request: one marked with this link, or the one this link is marked with
    rest = [(int(other[0]), str(other[1])) for other in (*marked, root) if other[1] is not None]
    linkstates.renew(connection, wg_id, rest, now=now, online=online_seconds, tasks=[cast(UUID, row[3]), watcher])
    org = _org_of(connection, wg_id)
    _user_audit(connection, user, (org, wg_id), now=now, action=UNLINKED, row=row)
    same.audit(connection, wg_id, same.Actor("user", user, org), moved, now=now)
    mark_frame(connection, effects, row[3])


def set_assignee(
    connection: Connection,
    user: UUID,
    wg_id: UUID,
    *,
    epoch: int,
    tag: str,
    assignee: UUID | None,
    now: datetime,
    by_person: bool = False,
    online_seconds: int = 0,
    effects: Effects | None = None,
) -> dict[str, Any]:
    """Set the responsible person of a link by hand, or return it to its task's with None (module docstring):
    `{assignee_id}` as stored now, with `by_person` (the feature `pulls_stale_by_person`) also the link's responsible
    person now (`person_id`, `responsible_sql`). `task:write` in the workgroup is checked by the route; the person is
    checked as a task's (`check_assignee`, an active user member of the organization). The stored person of the link and
    the figures per person change in this transaction (`linkstates.renew`); a request that changes nothing sends no
    frame of it (`effects`, `linkstates.tell`)."""
    from agent_hub.contexts import linkstates  # noqa: PLC0415 - the job imports this area's readers
    from agent_hub.tasks.fields import check_assignee  # noqa: PLC0415 - the task fields import this area's readers

    row = _find(connection, wg_id, epoch, tag, lock=True)
    if row is None:
        raise HubError("not_found")
    org = _org_of(connection, wg_id)
    check_assignee(connection, org, assignee, "/assignee_id")
    stored = cast(
        tuple[UUID | None],
        connection.execute(
            "SELECT assignee_id FROM hub.pr_link WHERE wg_id = %s AND epoch = %s AND tag = %s", (wg_id, epoch, tag)
        ).fetchone(),
    )[0]
    if stored == assignee:
        recorder.unchanged()
    else:
        connection.execute(
            "UPDATE hub.pr_link SET assignee_id = %s WHERE wg_id = %s AND epoch = %s AND tag = %s",
            (assignee, wg_id, epoch, tag),
        )
        linkstates.hold(connection, wg_id)
        linkstates.renew(connection, wg_id, [(epoch, tag)], now=now, online=online_seconds)
        if effects is not None:  # the row names the person set by hand too, so it is another one in every case
            linkstates.tell(connection, wg_id, effects)
        _user_audit(
            connection,
            user,
            (org, wg_id),
            now=now,
            action=ASSIGNED,
            row=row,
            assignee_id=None if assignee is None else str(assignee),
        )
    answer: dict[str, Any] = {"assignee_id": None if assignee is None else str(assignee)}
    if by_person:
        answer["person_id"] = _person_of(connection, wg_id, epoch, tag)
    return answer


def expire(connection: Connection, now: datetime) -> int:
    """Delete the uploads without a chunk for `STALE_UPLOAD`; the number of objects removed. They move with their
    chunks to the archives (rule E-66). A workspace copy stored before 2026-12-12 stays where it is (KONZEPT E-66)."""
    removed = connection.execute(
        "DELETE FROM hub.context_object WHERE state = 'uploading' AND updated_at < %s AND kind <> %s RETURNING id",
        (now - STALE_UPLOAD, WORKSPACE),
    ).fetchall()
    return len(removed)
