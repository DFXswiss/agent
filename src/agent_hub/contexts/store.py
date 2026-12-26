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
`AGENT_HUB_CONTEXT_ORG_BYTES` (checked under a per-organisation advisory lock, so parallel uploads cannot overshoot).
A refusal for a quota is recorded: the route writes the audit row `session.context_refused {reason, scope, limit, used,
requested, declared?}` (actor the device, result `denied`) in a transaction of its own, after the refused one was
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
a new device link is audited `session.pr_linked {epoch}` as before.

A person links a pull request by its address (`link_by_user`, `wg:write` checked by the route) with
`{epoch, tag, sealed, task_id}`: the task must lie in the workgroup (`400 request_invalid` at `/task_id`) and the
epoch must be the workgroup's current one (`400 epoch_stale`), so a client never adds a link under a key the
workgroup has rotated away from. A new row answers `created: true` (audit `pr.linked {epoch, replaced: false}`, actor
the user); a tag linked already under that epoch answers `created: false` with the existing row, whoever made it -
an existing link is never moved silently. `unlink` removes a person's link (`pr.unlinked {epoch}`); a link the device
registered is a fact of the task and stays (`409 id_conflict`); an unknown one is `404 not_found`.

A device assigned to the workgroup reads one tag with `device_pr_link` (`GET /v1/device/pr-links/{wg}/{epoch}/{tag}`,
`device:wg`; the CI controller's attribution of a pull request created on another device, spec 16 section 18.6); for
any other workgroup the tag names nothing (`404 not_found`).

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
`stale`, whether the link is older than `STALE_AFTER` (24 hours; an open pull request should not be): the hub decides
the age, so a filter, a sort and a counter of the client never draw a line of their own (rule E-58). The first page of
a workgroup's open list (`state=open`, no task, no cursor) carries `counts` over every open pull request of the
workgroup (its counted link, below), not only the page's: `open`, `conflict` (kept watch state `conflict`), `untold`
(past the bound of ADR-608), `waiting` (auto-merge waiting, ADR-695) and `stale` - so the counters of the page never
say "of the links loaded so far".
A pull request linked under several key epochs of the workgroup is one row of the workgroup's open list and counts once
in each figure, by the rule of `agent_hub.contexts.same` (contracts/changes/PR-LINK-SAME.md): the link the conflict
watch watches now, else the newest that has not ended, with the age of its oldest link that has not ended; `aliases` of
a device's link name its other tags.
`set_assignee` (`PUT /v1/workgroups/{wg}/pr-links/{epoch}/{tag}/assignee`, `task:write` in the workgroup, the right a
task's person is changed with) stores the person, an active user member of the organization as for a task
(`agent_hub.tasks.fields.check_assignee`, else `400 request_invalid` at `/assignee_id`), or null; a change is audited
`pr.assignee {epoch, assignee_id}`, the same value again changes nothing.
While the feature `pulls_stale_by_person` is on (contracts/changes/PR-STALE-BY-PERSON.md) every row of the list, the
link of `link_by_user` and the answer of `set_assignee` also carry `person_id`, the link's responsible person by the
hub's one rule (`responsible_sql`), and the first page of a workgroup's open list carries `stale_people`, the links of
`counts.stale` per person (`stale_people`), counted from the same rows of one statement, so the numbers add up to that
figure and agree with the page's rows.

The task row carries the number of the task's links and of those without an outcome (`agent_hub.sessions.rows`,
`pr_links`, `pr_open`), and the "no PR" mark (contracts/changes/DRAFT-PR.md, `no_pr_at`) is derived from the links as
well, so every change of a task's links - a device's new or replacing link, a person's link or unlink, and an outcome
(`agent_hub.tasks.completion`) - records the task's `task` frame (`mark_frame`), and the task list and the situation
view show the new counts and drop or show the badge at once.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit import recorder
from agent_hub.audit.chain import AuditRow, DetailValue, append_audit
from agent_hub.automerge import store as automerge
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
from agent_hub.tasks import obligations

Connection = psycopg.Connection[Any]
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
STALE_AFTER = timedelta(hours=24)
"""A link older than this is `stale` in the list and counted as such (module docstring): an open pull request should
not be older than a day (the owner's order of 2026-12-14)."""
LIST_DEFAULT = 100
LIST_MAX = 200
LINKS_TOTAL_MAX = 10_000
"""The most links the `total` of a list counts (`list_links`): the count reads at most one more, so a total of
`LINKS_TOTAL_MAX` + 1 says "more than `LINKS_TOTAL_MAX`" (the contract's `maximum`)."""
PEOPLE_MAX = 50
"""The most persons a short answer of `stale_people` and `open_people` may ask for (`people` of the list)."""
NEWEST, OLDEST, NEED = "newest", "oldest", "need"
SORTS = (NEWEST, OLDEST, NEED)
"""The orders of a workgroup's open list (`Choice.sort`)."""
KEPT = ("conflict", "untold", "checking", "clean", "unknown")
"""What the filter `kept` of a workgroup's open list takes (`Choice.kept`): a state the conflict watch keeps, `untold`
(past the bound of ADR-608) or `unknown` (no state kept yet)."""
AUTO = ("waiting", "merging", "stopped")
"""What the filter `auto` of a workgroup's open list takes (`Choice.auto`): the auto-merge state a row shows
(`automerge.view`; a link that is `merged` is not open). Written out, not read from `automerge`: that module may still
be loading here."""
_LINK_COLUMNS = "epoch, tag, sealed, task_id, session_id, linked_by, created_at, outcome, outcome_at"
_LINK_ORDER = ' ORDER BY created_at DESC, epoch DESC, tag COLLATE "C" DESC'
_PAGE_SEALED = (
    'CASE WHEN row_number() OVER (ORDER BY created_at DESC, epoch DESC, tag COLLATE "C" DESC) <= %s THEN sealed END'
)
"""The sealed body of a row of the first open page only (the first `%s` rows in the list's order, the rows the answer
shows), NULL for the rows beyond it that only the figures read (`list_links`)."""
_COUNTED_COLUMNS = _LINK_COLUMNS.replace("sealed", _PAGE_SEALED)
"""`_LINK_COLUMNS` with `_PAGE_SEALED` in place of the body."""
_BARE_COLUMNS = _LINK_COLUMNS.replace("sealed", "sealed IS NOT NULL")
"""`_LINK_COLUMNS` with whether the link has a body in place of the body (`_chosen`, which reads every open link)."""
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
REFUSED = "session.context_refused"
_OBJECT = (
    "SELECT org_id, wg_id, task_id, session_id, author_id, state, chunks, size, manifest_text, sig, created_at,"
    " completed_at, epoch, digest, kind FROM hub.context_object WHERE id = %s"
)
CONTEXT = "context"
"""The one kind the hub takes (module docstring)."""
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
    size: int | None = None,
) -> bool:
    """Store one sealed chunk of a checkpoint (module docstring); True when the identical chunk was stored before.
    `size` is the sealed size of the whole object the device declares (None: not declared)."""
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
    stored = connection.execute(
        "SELECT ct FROM hub.context_chunk WHERE object_id = %s AND chunk_index = %s", (object_id, index)
    ).fetchone()
    if stored is not None:
        if bytes(stored[0]) != ct:
            raise HubError("id_conflict")
        return True
    if row[2] != "uploading":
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
            declared=size,
        )
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s, hashtext(%s))", (CONTEXT_LOCK, str(session.org_id)))
    used = int(
        cast(
            tuple[int],
            connection.execute(
                "SELECT COALESCE(SUM(size), 0) FROM hub.context_object WHERE org_id = %s AND kind = %s",
                (session.org_id, CONTEXT),
            ).fetchone(),
        )[0]
    )
    org_limit = limits.org_bytes
    if used + len(ct) > org_limit:
        raise QuotaRefused(
            session, object_id, scope="org", limit=org_limit, used=used, requested=len(ct), declared=size
        )
    connection.execute(
        "INSERT INTO hub.context_chunk (object_id, chunk_index, ct, sha256) VALUES (%s, %s, %s, %s)",
        (object_id, index, ct, context.chunk_hash(ct)),
    )
    connection.execute(
        "UPDATE hub.context_object SET chunks = chunks + 1, size = size + %s, updated_at = %s WHERE id = %s",
        (len(ct), now, object_id),
    )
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
    append_audit(
        connection,
        AuditRow(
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
        ),
    )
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


def _chunk(connection: Connection, object_id: UUID, index: int) -> dict[str, Any]:
    found = connection.execute(
        "SELECT ct FROM hub.context_chunk WHERE object_id = %s AND chunk_index = %s", (object_id, index)
    ).fetchone()
    if found is None:
        raise HubError("not_found")
    return {"ct": b64u_encode(bytes(found[0]))}


def get_chunk(connection: Connection, view: DeviceView, object_id: UUID, index: int) -> dict[str, Any]:
    """`{ct}` of one chunk of a complete checkpoint of an assigned workgroup."""
    _complete(connection, view, object_id)
    return _chunk(connection, object_id, index)


def _log(connection: Connection, task_id: UUID, object_id: UUID) -> tuple[Any, ...]:
    row = connection.execute(_OBJECT, (object_id,)).fetchone()
    if row is None or row[5] != "complete" or row[14] != "log" or row[2] != task_id:
        raise HubError("not_found")
    return cast(tuple[Any, ...], row)


def task_log(connection: Connection, task_id: UUID, object_id: UUID) -> dict[str, Any]:
    """`{manifest, sig, created_at, completed_at}` of a complete log of the task (the route checks `task:read`)."""
    return _described(_log(connection, task_id, object_id))


def task_log_chunk(connection: Connection, task_id: UUID, object_id: UUID, index: int) -> dict[str, Any]:
    """`{ct}` of one chunk of a complete log of the task."""
    _log(connection, task_id, object_id)
    return _chunk(connection, object_id, index)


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
    # an open pull request is an input of the attention record ("waiting for the merge", HOT-53)
    from agent_hub.attention import store as attention  # noqa: PLC0415 - the attention area reads this table

    attention.refresh(connection, session.task_id, now, effects or Effects())
    mark_frame(connection, effects, session.task_id)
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
    replayed = _link_pr(connection, session, device, epoch=epoch, tag=tag, sealed=sealed, now=now, effects=effects)
    same.join(connection, session.wg_id, (epoch, tag), found)
    same.settle(connection, session.wg_id, found.held | {(epoch, tag)})
    changes = same.net(connection, session.wg_id, found, found.held | {(epoch, tag)})
    if changes:
        actor = same.Actor("device", device, session.org_id, session_id=session.session_id, device_id=device)
        same.audit(connection, session.wg_id, actor, changes, now=now)
    return replayed


def _link_pr(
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
    """`link_pr` of a checked session and epoch, without the aliases."""
    if new_link(connection, session, device, epoch=epoch, tag=tag, sealed=sealed, now=now, effects=effects):
        return False
    found = cast(tuple[Any, ...], _find(connection, session.wg_id, epoch, tag, lock=True))
    if found[5] is not None:
        connection.execute(
            "UPDATE hub.pr_link SET task_id = %s, session_id = %s, linked_by = NULL, sealed = %s, created_at = %s"
            " WHERE wg_id = %s AND epoch = %s AND tag = %s",
            (session.task_id, session.session_id, sealed, now, session.wg_id, epoch, tag),
        )
        _device_audit(connection, session, device, now=now, action=LINKED, tag=tag, epoch=epoch, replaced=True)
        if str(found[3]) != str(session.task_id):
            # what the other task was told is not this task's; after the audit (audit lock before the watch row, the
            # lock order of the conflict watch's report)
            watch.forget_task(connection, session.wg_id, epoch, tag)
        from agent_hub.attention import store as attention  # noqa: PLC0415 - the attention area reads this table

        attention.refresh(connection, session.task_id, now, effects or Effects())
        for task_id in dict.fromkeys((session.task_id, found[3])):  # the person's task may have lost its link
            mark_frame(connection, effects, task_id)
        return False
    if found[3] != session.task_id:
        raise HubError("id_conflict")
    if sealed is not None and found[4] == session.session_id and found[2] != sealed:
        # the same session of this device seals its link again (a pull request it adopted, CI-02): only the body
        connection.execute(
            "UPDATE hub.pr_link SET sealed = %s WHERE wg_id = %s AND epoch = %s AND tag = %s",
            (sealed, session.wg_id, epoch, tag),
        )
        _device_audit(connection, session, device, now=now, action=RESEALED, tag=tag, epoch=epoch)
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
    learn which task and session created a pull request on another device (spec 16 section 18.6)."""
    if not view.reads_wg(wg_id):
        raise HubError("not_found")
    return pr_link(connection, wg_id, epoch, tag)


def _cursor(at: datetime, epoch: int, tag: str, sort: str = NEWEST, rank: int = 0) -> str:
    """The opaque position of a row: its time in microseconds since the Unix epoch, its epoch and its tag; in another
    order than newest first also that order, and its rank in the order `need` (`OpenFacts.rank`)."""
    place: dict[str, Any] = {"at": (at - _EPOCH) // timedelta(microseconds=1), "epoch": epoch, "tag": tag}
    if sort != NEWEST:
        place["sort"] = sort
    if sort == NEED:
        place["rank"] = rank
    return b64u_encode(canonical(place))


Place = tuple[datetime, int, str, int]
"""A position in a list: `created_at`, epoch, tag and, in the order `need`, the rank (0 in the others)."""


def _place(text: str, sort: str) -> Place:
    """The position of a cursor `_cursor` made for the order `sort`; anything else, also a cursor of another order, is
    `400 request_invalid` at `/cursor`."""
    found: Place | None = None
    try:
        data = json.loads(b64u_decode(text))
        at, epoch, tag = _EPOCH + timedelta(microseconds=data["at"]), data["epoch"], data["tag"]
        rank = data["rank"] if sort == NEED else 0
        whole = type(epoch) is int and type(tag) is str and type(rank) is int
        if whole and _cursor(at, epoch, tag, sort, rank) == text:
            found = (at, epoch, tag, rank)
    except (CryptoError, ValueError, TypeError, KeyError, OverflowError):
        found = None
    if found is None:
        raise _invalid("/cursor")
    return found


def decode_cursor(text: str) -> tuple[datetime, int, str]:
    """`(created_at, epoch, tag)` of a cursor `_cursor` made for the order newest first (`_place`)."""
    return _place(text, NEWEST)[:3]


OPEN_FILTER = (
    " AND pr_link.outcome IS NULL AND NOT EXISTS (SELECT 1 FROM hub.pr_link_watch w WHERE w.wg_id = pr_link.wg_id"
    " AND w.epoch = pr_link.epoch AND w.tag = pr_link.tag AND w.state IN ('merged', 'closed'))"
)
"""The links the hub keeps as open (`list_links` with `open_only`): no outcome and no kept state `merged` or `closed`
(ADR-608); the partial index `pr_link_open` (migration `20261212090638_pr_link_open`) serves them newest first."""


def responsible_sql() -> str:
    """The responsible person of the link `pr_link` as an SQL expression (contracts/changes/PR-STALE-BY-PERSON.md): the
    person a member set for the link by hand, else the responsible person of its task
    (`agent_hub.tasks.people.PERSON_SQL`: its person, else who opened it, an agent read as its user) - the one rule of
    the hub, for the rows (`person_id`), the answer of a change of the link's person and the breakdown
    (`stale_people`). A link's task always exists (`pr_link.task_id` is a foreign key) and has an owner, so the value
    is never null. One lookup of the task's primary key (and of an agent's) per row."""
    from agent_hub.tasks.people import PERSON_SQL  # noqa: PLC0415 - the task area imports this area's readers

    return f"(SELECT coalesce(pr_link.assignee_id, {PERSON_SQL}) FROM hub.task t WHERE t.id = pr_link.task_id)"


def link_opened_sql(link: str = "pr_link") -> str:
    """The time the pull request of the link `link` was opened, the age of the age filter (ADR-1516 section 11,
    `agent_hub.pulls.age`), as an SQL expression: GitHub's time of its opening as the central synchronizer stored it
    (`hub.core_pull.created_at`) for a pull request the link's involvement rows name in the clear - a device's row of
    the core organization writes the pull request under the row's own ID (`hub.core_pull_task`, ADR-1137 section 6,
    `agent_hub.pulls.tasks.link_operation`) -, else the time of the link itself (`created_at`), the closest time the
    hub holds for a sealed link that names no pull request it reads. Only the link's newest involvement row is looked at
    (every row of one link names the same pull request, and a device of today names it in each row): one probe of the
    end of the index `pr_involvement_pull` and of the primary key of `hub.core_pull_task` and the unique key of
    `hub.core_pull` per link, whatever the number of its rows."""
    return (
        "coalesce((SELECT cp.created_at FROM (SELECT i.id FROM hub.pr_involvement i"
        f" WHERE i.wg_id = {link}.wg_id AND i.epoch = {link}.epoch AND i.tag = {link}.tag"
        " ORDER BY i.at DESC, i.id DESC LIMIT 1) i JOIN hub.core_pull_task x ON x.id = i.id"
        f" JOIN hub.core_pull cp ON cp.repo_id = x.repo_id AND cp.number = x.number), {link}.created_at)"
    )


def age_filter(link: str = "pr_link") -> str:
    """The condition that keeps only the links whose pull request is older than the age of the age filter
    (`link_opened_sql` before a time given as the next parameter: the hub's time minus the bound; the feature
    `pulls_age_filter`, ADR-1516 section 11). A pull request opened exactly at that time is not older."""
    return f" AND {link_opened_sql(link)} < %s"


KEYS = " AND ({link}.epoch, {link}.tag) IN (SELECT k.epoch, k.tag FROM unnest(%s::int[], %s::text[]) AS k(epoch, tag))"
"""The condition that keeps only the links of the given keys (epochs, then tags, as the next two parameters): the
aggregates of a list with the age filter (`open_counts`, `untold_count_of`) count exactly the links its rows hold."""


_UNTOLD_KEYS = KEYS.format(link="l").replace("%s", "%(epochs)s", 1).replace("%s", "%(tags)s", 1)
"""`KEYS` for the link `l` of `watch._UNTOLD_COUNT`, with the names of its parameters."""


def person_filter() -> str:
    """The condition that keeps only the links of one responsible person (`responsible_sql` equal to a user ID given as
    the next parameter; the feature `pulls_one_page`, contracts/changes/PULLS-ONE-PAGE.md). It is a condition per row
    of the links the other conditions found - the open links of one workgroup from the partial index `pr_link_open` -,
    one lookup of the task's primary key (and of an agent's) each, never a read of the links by the person."""
    return f" AND {responsible_sql()} = %s"


NO_JIT = "SET LOCAL jit = off"
"""Run before the statements of a workgroup's open list, in the read's transaction (`list_links`; `SET LOCAL` ends with
it): the planner counts the probes of `same.counted` and `same.opened` per open link high, so from about 3,600 links
without an outcome on its estimate passes `jit_above_cost`, and compiling took about 33 ms in each of two statements
that run in 5 ms (ADR-1191; as `agent_hub.pulls.read.NO_JIT` and `agent_hub.models.access.NO_JIT` for theirs)."""


@dataclass(frozen=True)
class Choice:
    """How a workgroup's open list is ordered and filtered besides its person and age (contracts/changes/
    LISTS-LINKED-PULLS.md): `sort` one of `SORTS`, `kept` one of `KEPT`, `auto` one of `AUTO`."""

    sort: str = NEWEST
    kept: str | None = None
    auto: str | None = None

    @property
    def plain(self) -> bool:
        """Whether this is the list newest first with every link (the statements of `list_links` answer it)."""
        return self == EVERY_NEWEST


EVERY_NEWEST = Choice()
"""The open list newest first with every link, as without a choice."""


@dataclass(frozen=True)
class OpenFacts:
    """What the hub knows of each open link that `Choice` orders and filters by (`open_facts`), by `(epoch, tag)`: the
    kept watch state (no entry without a report), the links past the bound of ADR-608, and the auto-merge state a row
    shows."""

    watch: dict[tuple[int, str], str | None]
    untold: set[tuple[int, str]]
    auto: dict[tuple[int, str], str | None]

    def matches(self, row: Any, choice: Choice) -> bool:
        """Whether the link of a row passes the filters `kept` and `auto`, by the value the row shows."""
        key = (row[0], row[1])
        if choice.auto is not None and self.auto.get(key) != choice.auto:
            return False
        if choice.kept is None:
            return True
        if choice.kept == "untold":
            return key in self.untold
        return (self.watch.get(key) or "unknown") == choice.kept

    def rank(self, row: Any) -> int:
        """The rank of a row in the order `need`, what needs a person first: a conflict (0), a link past the bound (1),
        a stopped auto-merge (2), a link whose state is not known yet - none kept, one being checked, or a link without
        a body, which no client can open - (3), then the clean ones (4). A link whose state was kept `merged` or
        `closed` since the rows were read comes last (5)."""
        key = (row[0], row[1])
        kept = self.watch.get(key)
        ranks = (
            (5, kept in ("merged", "closed")),
            (0, kept == "conflict"),
            (1, key in self.untold),
            (2, self.auto.get(key) == "stopped"),
            (3, kept in (None, "checking") or not row[2]),
        )
        return next((rank for rank, holds in ranks if holds), 4)


@functools.cache
def _open_facts_of() -> str:
    """The kept watch state and the auto-merge state of the open links of the given keys (`KEYS`), read as
    `_open_counts_of` reads them for its figures: the links first (`OFFSET 0`), then one lookup of a primary key per
    fact. The auto-merge state is the one `automerge.view` shows of an open link: a stored `merging` or `merged` as it
    is; none for a link of a closed task or set `off`, by itself or through another link of its pull request
    (`automerge.PULL_OFF`); else the stored state, `waiting` before the first decision."""
    return (
        "SELECT pr_link.epoch, pr_link.tag, k.state,"
        f" CASE WHEN wa.state IN ('{automerge.MERGING}', '{automerge.MERGED}') THEN wa.state"
        f" WHEN wt.state = 'closed' OR ws.setting IS NOT DISTINCT FROM '{automerge.OFF}' OR {automerge.PULL_OFF}"
        f" THEN NULL ELSE COALESCE(wa.state, '{automerge.WAITING}') END"
        f" FROM (SELECT wg_id, epoch, tag, task_id FROM hub.pr_link WHERE wg_id = %s{KEYS} OFFSET 0) pr_link"
        " LEFT JOIN LATERAL (SELECT k.state FROM hub.pr_link_watch k"
        " WHERE k.wg_id = pr_link.wg_id AND k.epoch = pr_link.epoch AND k.tag = pr_link.tag LIMIT 1) k ON true"
        f"{automerge.WAITING_JOINS}"
    ).format(link="pr_link")


def open_facts(connection: Connection, wg_id: UUID, every: list[Any], *, now: datetime) -> OpenFacts:
    """`OpenFacts` of the open links `every` (rows of `list_links`) in two statements, whatever their number: the kept
    and the auto-merge states, and the links past the bound by the rule of the figure `untold`
    (`watch._UNTOLD_COUNT`, its links instead of their number)."""
    keys = ([row[0] for row in every], [row[1] for row in every])
    states = connection.execute(_open_facts_of(), (wg_id, *keys)).fetchall()
    statement = "SELECT l.epoch, l.tag" + watch._UNTOLD_COUNT.removeprefix("SELECT count(*)") + _UNTOLD_KEYS
    params = {"wg": wg_id, "bound": now - timedelta(seconds=watch.BOUND_S), "epochs": keys[0], "tags": keys[1]}
    untold = connection.execute(statement, params).fetchall()
    return OpenFacts(
        watch={(row[0], row[1]): row[2] for row in states},
        untold={(row[0], row[1]) for row in untold},
        auto={(row[0], row[1]): row[3] for row in states},
    )


def _facts_counts(every: list[Any], facts: OpenFacts, now: datetime) -> dict[str, int]:
    """`counts` (`open_counts`) from the facts of every open link, where a list ordered or filtered by them read them
    already: the same figures by the same rules, no statement more."""
    return {
        "open": len(every),
        "conflict": sum(1 for state in facts.watch.values() if state == "conflict"),
        "untold": len(facts.untold),
        "waiting": sum(1 for state in facts.auto.values() if state == "waiting"),
        "stale": sum(1 for row in every if row[6] <= now - STALE_AFTER),
    }


def _chosen(rows: list[Any], facts: OpenFacts, sort: str, place: Place | None) -> list[Any]:
    """The rows - given newest first - in the order `sort`, those after `place` only. Each page orders every open link
    again by what the hub knows now, so a link whose rank changed between two pages can be missing from the later page
    or be in both; a client keeps one row per link."""

    def position(row: Any) -> tuple[Any, ...]:
        return (row[6], row[0], row[1])

    if sort == OLDEST:
        ordered = rows[::-1]
        return ordered if place is None else [row for row in ordered if position(row) > place[:3]]
    if sort == NEWEST:
        return rows if place is None else [row for row in rows if position(row) < place[:3]]
    ranked = sorted(rows, key=facts.rank)  # stable: newest first within a rank
    if place is None:
        return ranked
    after, rank = place[:3], place[3]
    return [row for row in ranked if facts.rank(row) > rank or (facts.rank(row) == rank and position(row) < after)]


def _with_bodies(connection: Connection, wg_id: UUID, rows: list[Any]) -> list[Any]:
    """The rows of a page (`_BARE_COLUMNS`) with their sealed bodies, read by the primary key."""
    keys = ([row[0] for row in rows], [row[1] for row in rows])
    found = connection.execute(
        f"SELECT epoch, tag, sealed FROM hub.pr_link WHERE wg_id = %s{KEYS.format(link='pr_link')}", (wg_id, *keys)
    ).fetchall()
    bodies = {(row[0], row[1]): row[2] for row in found}
    return [(*row[:2], bodies.get((row[0], row[1])), *row[3:]) for row in rows]


def _conditions(
    wg_id: UUID,
    *,
    task_id: UUID | None,
    open_only: bool,
    obligation_only: bool,
    person: UUID | None,
    bound: datetime | None,
) -> tuple[str, list[object]]:
    """The condition on the links of a list (`list_links`) and its parameters."""
    where = "wg_id = %s"
    params: list[object] = [wg_id]
    if task_id is not None:
        # the task's own links, and the links of closed tasks it is the watching task of (ADR-608, "Adopted links")
        where += (
            " AND (task_id = %s OR ((epoch, tag) IN (SELECT i.epoch, i.tag FROM hub.pr_involvement i"
            f" WHERE i.wg_id = %s AND i.task_id = %s) AND {watch.watched_for('pr_link')}))"
        )
        params = [*params, task_id, wg_id, task_id, task_id]
    if open_only and task_id is not None:
        where += OPEN_FILTER
    if obligation_only:
        where, params = where + obligations.OPEN_FILTER, [*params, wg_id, wg_id]
    if person is not None:
        where, params = where + person_filter(), [*params, person]
    if bound is not None:
        where, params = where + age_filter(), [*params, bound]
    return where, params


def _items(
    connection: Connection,
    wg_id: UUID,
    rows: list[Any],
    *,
    now: datetime,
    online_seconds: int,
    task_id: UUID | None,
    by_person: bool,
) -> list[dict[str, Any]]:
    """The `pr_link_row` of each row of a page with what the hub knows of it (`list_links`)."""
    keys = [(row[0], row[1]) for row in rows]
    # the watch, untold and auto-merge facts are read for the page's keys only; the figures of every counted open link
    # come from aggregates by the same rules (`open_counts`, ADR-1191 section 6)
    found = watch.watches(connection, wg_id, keys, now=now)
    untold = watch.untold(connection, wg_id, keys, now=now, online_seconds=online_seconds)
    merges = automerge.views(connection, wg_id, keys)  # ADR-695 section 10 point 7
    owed = obligations.views(connection, wg_id, keys)  # ADR-1153
    return [
        {
            **_link_row(row),
            "watch": found.get((row[0], row[1])),
            "untold": untold.get((row[0], row[1])),
            "auto_merge": merges[(row[0], row[1])],
            "obligation": owed[(row[0], row[1])],
            "assignee_id": None if row[9] is None else str(row[9]),
            "stale": _stale(row, found.get((row[0], row[1])), now),
            **({} if task_id is None or row[3] == task_id else {"watching_task_id": str(task_id)}),
            **({"person_id": str(row[10])} if by_person else {}),
        }
        for row in rows
    ]


def _total(connection: Connection, source: str, where: str, params: Sequence[object]) -> int:
    """The number of the links of a list, `LINKS_TOTAL_MAX` + 1 for every number above `LINKS_TOTAL_MAX`: the count
    ends there, however many links a workgroup ever had (ADR-1191)."""
    statement = f"SELECT count(*) FROM (SELECT 1 FROM {source} WHERE {where} LIMIT %s) counted"
    found = cast(tuple[int], connection.execute(statement, (*params, LINKS_TOTAL_MAX + 1)).fetchone())
    return found[0]


def list_links(
    connection: Connection,
    wg_id: UUID,
    *,
    task_id: UUID | None,
    cursor: str | None,
    limit: int,
    now: datetime,
    online_seconds: int,
    open_only: bool = False,
    obligation_only: bool = False,
    by_person: bool = False,
    person: UUID | None = None,
    open_people_too: bool = False,
    older: str | None = None,
    choice: Choice = EVERY_NEWEST,
    total: bool = False,
    people: int | None = None,
) -> dict[str, Any]:
    """`{items: [pr_link_row], next_cursor}` of a workgroup or of one of its tasks, newest first (module docstring);
    `now` is the hub's time, by which each row's `watch` says whether its state is current (`watch.watches`) and its
    `untold` whether the link is past the bound of ADR-608 (`watch.untold`, with the devices' `online_seconds`).
    `open_only` keeps only the links the hub keeps as open (`OPEN_FILTER`, `GET .../pr-links?state=open`; of a
    workgroup without `task_id` the counted link of each pull request only, `same.counted_link`), so a client
    that lists the open pull requests reads one page instead of every link the workgroup ever had. A task's list also
    holds the links of closed tasks that the task is the watching task of (ADR-608, "Adopted links": the conflict, its
    `untold` and the task's `blocked/conflict_untold` belong to that task), each marked `watching_task_id` (the task):
    its body stays bound to the task that opened it. Every row shows what its merge left open (`obligation`, ADR-1153:
    `obligations.views`), and `obligation_only` keeps only the links whose obligation is open
    (`obligations.OPEN_FILTER`, `GET .../pr-links?state=obligation`): the owner's list of "merged, review pending" and
    "merged, fix pending". `by_person` (the feature `pulls_stale_by_person`) adds each row's responsible person
    (`person_id`, `responsible_sql`) and to the first page of a workgroup's open list `stale_people`, read in the same
    statement as the rows and figures it belongs to (`stale_people`). `person` (the query `person` of the feature
    `pulls_one_page`, contracts/changes/PULLS-ONE-PAGE.md) keeps only the links whose responsible person is that user
    (`person_filter`): in the rows, `next_cursor`, every figure of `counts` and `stale_people` alike. With
    `open_people_too` (the same feature) the first page with `stale_people` also carries `open_people`, the open links
    per responsible person, counted from the very rows of `counts` (`open_people`), so no statement is added. `older`
    (the query `age` of the feature `pulls_age_filter`, one of `agent_hub.pulls.age.AGES`, ADR-1516 section 11) keeps
    only the links whose pull request was opened before `now` minus that bound (`age_filter`), alone or with
    `person`: in the rows, `next_cursor`, every figure of `counts`, `stale_people` and `open_people` alike.

    `choice` (contracts/changes/LISTS-LINKED-PULLS.md; a workgroup's open list only) orders and filters the open links
    by what the hub knows of each (`OpenFacts`): every page reads every open link once without its body, its facts in
    two statements, and the body of the page's rows. `counts`, `stale_people` and `open_people` keep counting every
    open link of the person and age, whatever `choice`. With `total` the first page of any list says how many links
    the list holds with all its filters (`_total`); with `people` the first page of the open list names only that many
    persons of `stale_people` and `open_people` (`_people`)."""
    column = responsible_sql() if by_person else "NULL"
    bound = None if older is None else now - timedelta(hours=cast(int, age.hours(older)))
    place = None if cursor is None else _place(cursor, choice.sort)
    of_workgroup = open_only and task_id is None
    where, params = _conditions(
        wg_id, task_id=task_id, open_only=open_only, obligation_only=obligation_only, person=person, bound=bound
    )
    source = "hub.pr_link"
    if of_workgroup:
        # a pull request linked under several key epochs is one row of the workgroup's open list: the link that stands
        # for it (`same.counted_link`), with the age of its oldest link that has not ended (`same.opened`) as the row's
        # `created_at`, by which the rows are ordered, paged and counted stale (contracts/changes/PR-LINK-SAME.md);
        # a task's list keeps each of the task's links
        connection.execute(NO_JIT)
        source = (
            "(SELECT wg_id, epoch, tag, sealed, task_id, session_id, linked_by,"
            f" {same.opened('pr_link')} AS created_at, outcome, outcome_at, assignee_id FROM hub.pr_link"
            f" WHERE pr_link.wg_id = %s{OPEN_FILTER}{same.counted_link()}) pr_link"
        )
        params = [wg_id, *params]
    # the first page of a workgroup's open list also counts every open pull request (`counts`, PR-AGE-RESPONSIBLE, and
    # `stale_people`, PR-STALE-BY-PERSON): one statement reads its counted link (`same.counted_link`, PR-LINK-SAME), so
    # the page's rows, the figures and the persons come from one snapshot and agree in one answer even while links
    # change; the page is its first rows, and only they carry the wide sealed body (`_PAGE_SEALED`), the other rows only
    # what the figures read. `open`, `stale` and `stale_people` are counted from these rows; the facts of the other
    # figures come from aggregates (`open_counts`), never from reading every counted link's facts (ADR-1191 section 6).
    counting = of_workgroup and cursor is None
    facts: OpenFacts | None = None
    matching: int | None = None
    if of_workgroup and not choice.plain:
        every = connection.execute(
            f"SELECT {_BARE_COLUMNS}, assignee_id, {column} FROM {source} WHERE {where}{_LINK_ORDER}", params
        ).fetchall()
        facts = open_facts(connection, wg_id, every, now=now)
        matched = [row for row in every if facts.matches(row, choice)]
        matching = len(matched)
        rows = _with_bodies(connection, wg_id, _chosen(matched, facts, choice.sort, place)[: limit + 1])
    elif counting:
        every = connection.execute(
            f"SELECT {_COUNTED_COLUMNS}, assignee_id, {column} FROM {source} WHERE {where}{_LINK_ORDER}",
            (limit, *params),
        ).fetchall()
        matching = len(every)
        rows = every[: limit + 1]
    else:
        after = "" if place is None else ' AND (created_at, epoch, tag COLLATE "C") < (%s, %s, %s)'
        rows = every = connection.execute(
            f"SELECT {_LINK_COLUMNS}, assignee_id, {column} FROM {source} WHERE {where}{after}{_LINK_ORDER} LIMIT %s",
            (*params, *(() if place is None else place[:3]), limit + 1),
        ).fetchall()
    last = rows[limit - 1] if len(rows) > limit else None
    rank = 0 if facts is None or last is None else facts.rank(last)
    page = rows[:limit]
    answer: dict[str, Any] = {
        "items": _items(
            connection, wg_id, page, now=now, online_seconds=online_seconds, task_id=task_id, by_person=by_person
        ),
        "next_cursor": None if last is None else _cursor(last[6], last[0], last[1], choice.sort, rank),
        "titles": titles(connection, wg_id, list(dict.fromkeys(row[3] for row in page))),
    }
    if counting:
        answer["counts"] = (
            open_counts(connection, wg_id, every, now=now, person=person, opened_before=bound)
            if facts is None
            else _facts_counts(every, facts, now)
        )
        if by_person:
            answer.update(_people(every, now=now, limit=people, open_too=open_people_too))
    if total and cursor is None:
        if matching is None:  # a list that ends on its first page is counted by its rows
            matching = len(rows) if last is None else _total(connection, source, where, params)
        answer["total"] = min(matching, LINKS_TOTAL_MAX + 1)
    return answer


def _stale(row: Any, kept: dict[str, Any] | None, now: datetime) -> bool:
    """Whether a link is older than 24 hours and still open (`stale` of a row): no outcome and no kept watch state
    `merged` or `closed` - the hub's open filter (`OPEN_FILTER`) -, so an ended pull request is never flagged."""
    ended = row[7] is not None or (kept or {}).get("state") in ("merged", "closed")
    return not ended and row[6] <= now - STALE_AFTER


def stale_people(every: list[Any], *, now: datetime) -> list[dict[str, Any]]:
    """`stale_people` of a workgroup's open list (contracts/changes/PR-STALE-BY-PERSON.md): per responsible person
    (index 10 of the rows, `responsible_sql`) the number of counted open links (one per pull request,
    `same.counted_link`) older than `STALE_AFTER`, the most first, then by
    the person's ID. Counted from the very rows and the very line of `open_counts`, so the numbers add up to `stale`
    of `counts` exactly; the person of every link is a user ID, never null, so there is no row without a person."""
    found: dict[str, int] = {}
    for row in every:
        if row[6] <= now - STALE_AFTER:
            found[str(row[10])] = found.get(str(row[10]), 0) + 1
    return [{"person_id": person, "count": count} for person, count in sorted(found.items(), key=_by_count)]


def open_people(every: list[Any]) -> list[dict[str, Any]]:
    """`open_people` of a workgroup's open list (contracts/changes/PULLS-ONE-PAGE.md): per responsible person (index 10
    of the rows, `responsible_sql`) the number of its counted open links (one per pull request, `same.counted_link`),
    the most first, then by the person's ID - counted from
    the very rows of `counts`, so the numbers add up to `open` of `counts` exactly."""
    found: dict[str, int] = {}
    for row in every:
        found[str(row[10])] = found.get(str(row[10]), 0) + 1
    return [{"person_id": person, "count": count} for person, count in sorted(found.items(), key=_by_count)]


def _people(every: list[Any], *, now: datetime, limit: int | None, open_too: bool) -> dict[str, Any]:
    """The open links per person on the first page of a workgroup's open list: `stale_people` and, with `open_too`,
    `open_people`. With `limit` (the query `people`) only the first `limit` persons of each with the number of persons
    in all (`stale_people_total`, `open_people_total`), and each person of `open_people` also carries `stale`, the
    links of it older than `STALE_AFTER`: the first persons of the two lists need not be the same."""
    stale = stale_people(every, now=now)
    opened = open_people(every) if open_too else None
    if limit is None:
        return {"stale_people": stale, **({} if opened is None else {"open_people": opened})}
    answer: dict[str, Any] = {"stale_people": stale[:limit], "stale_people_total": len(stale)}
    if opened is not None:
        old = {entry["person_id"]: entry["count"] for entry in stale}
        answer["open_people"] = [{**entry, "stale": old.get(entry["person_id"], 0)} for entry in opened[:limit]]
        answer["open_people_total"] = len(opened)
    return answer


def _by_count(item: tuple[str, int]) -> tuple[int, str]:
    return -item[1], item[0]


@functools.cache
def _open_counts_of() -> str:
    """`_open_counts` with the slot `{person}` for the condition of one responsible person (`person_filter`). Built at
    the first call, never at import, as `same.counted_link` is (Review 1 at `7af7f370`)."""
    return (
        f"SELECT count(*) FILTER (WHERE k.state = 'conflict'), count(*) FILTER (WHERE {automerge.WAITING_SQL})"
        " FROM (SELECT wg_id, epoch, tag, task_id FROM hub.pr_link"
        f" WHERE pr_link.wg_id = %s{OPEN_FILTER}{same.counted_link()}{{person}} OFFSET 0) pr_link"
        " LEFT JOIN LATERAL (SELECT k.state FROM hub.pr_link_watch k"
        " WHERE k.wg_id = pr_link.wg_id AND k.epoch = pr_link.epoch AND k.tag = pr_link.tag LIMIT 1) k ON true"
        f"{automerge.WAITING_JOINS}"
    ).format(link="pr_link", person="{person}")


def _open_counts() -> str:
    """`conflict` and `waiting` of `counts` in one aggregate over the counted open links (`OPEN_FILTER`, the partial
    index `pr_link_open`, and `same.counted_link`, one link per pull request): the kept watch state of an open link (no
    outcome) is its watch row's (`watch.watches`); `waiting` is the rule of `automerge.view` in SQL
    (`automerge.WAITING_SQL`). The open links are found first (`OFFSET 0` keeps the planner from moving the filter after
    the joins), then each fact of an open link is one lookup of its table's primary key, whatever the planner expects
    (`automerge.WAITING_JOINS`): no fact is read for a link without an outcome that the watch read `merged` or
    `closed`, and no table is read by the workgroup alone once per link (ADR-1191)."""
    return _open_counts_of().format(person="")


def open_counts(
    connection: Connection,
    wg_id: UUID,
    every: list[Any],
    *,
    now: datetime,
    person: UUID | None = None,
    opened_before: datetime | None = None,
) -> dict[str, int]:
    """`counts` of a workgroup's open list (module docstring) over every open pull request, its counted link only
    (`same.counted_link`, contracts/changes/PR-LINK-SAME.md), by the rules of the rows: `open` and `stale`
    (`STALE_AFTER`, as `_stale`) from the rows of every counted open link (`every`, index 6 the creation time) - the
    very rows and line of `stale_people`, so its numbers add up to `stale` exactly -, `conflict` (`watch`) and `waiting`
    (`automerge.WAITING_SQL`, the rule of `automerge.view`) from one aggregate and `untold` from `untold_count_of`
    (the aggregate `watch._UNTOLD_COUNT` with `same.counted_link`). No figure reads every open link's facts one by one
    (ADR-1191 section 6: before, the first page read the watch, untold and auto-merge facts of every open link,
    230-710 ms at 400). With `person` every figure counts only that responsible person's links (`person_filter`;
    `every` is filtered by the caller). With `opened_before` (the age filter) every figure counts only the links whose
    pull request was opened before it (`age_filter`; `every` is filtered by the caller as well): there the aggregates
    take exactly the keys of `every` (`KEYS`), which the caller's statement found by the same conditions, instead of
    evaluating the person and the age of every open link again (ADR-1191: each condition is a lookup per link)."""
    keys = None if opened_before is None else ([row[0] for row in every], [row[1] for row in every])
    if keys is not None:
        statement = _open_counts_of().format(person=KEYS.format(link="pr_link"))
        found = cast(tuple[int, int], connection.execute(statement, (wg_id, *keys)).fetchone())
    elif person is None:
        found = cast(tuple[int, int], connection.execute(_open_counts(), (wg_id,)).fetchone())
    else:
        statement = _open_counts_of().format(person=person_filter())
        found = cast(tuple[int, int], connection.execute(statement, (wg_id, person)).fetchone())
    return {
        "open": len(every),
        "conflict": found[0],
        "untold": untold_count_of(connection, wg_id, now=now, person=person, keys=keys),
        "waiting": found[1],
        "stale": sum(1 for row in every if row[6] <= now - STALE_AFTER),
    }


def untold_count_of(
    connection: Connection,
    wg_id: UUID,
    *,
    now: datetime,
    person: UUID | None,
    keys: tuple[list[int], list[str]] | None = None,
) -> int:
    """`untold` of `counts`: without `person` and `keys` the aggregate `watch._UNTOLD_COUNT` over the counted link of
    each pull request (`same.counted`, contracts/changes/PR-LINK-SAME.md); with `person` (the query `person`
    of the feature `pulls_one_page`) the same aggregate of `watch` (its statement unchanged, `watch._UNTOLD_COUNT`) with
    one more condition, the responsible person of the link `l` by the rule of `responsible_sql` over its task `t`, which
    the statement joins already - so the figure counts exactly the person's links of the whole one; with `keys` (the
    epochs and tags of the open links a list with the age filter found, the feature `pulls_age_filter`) the links of
    those keys alone (`KEYS`), which the caller's statement found with the person and the age already."""
    bound = now - timedelta(seconds=watch.BOUND_S)
    if keys is not None:
        statement = watch._UNTOLD_COUNT + _UNTOLD_KEYS
        found = connection.execute(statement, {"wg": wg_id, "bound": bound, "epochs": keys[0], "tags": keys[1]})
        return int(cast(tuple[int], found.fetchone())[0])
    # the counted link of each pull request only (`same.counted`, contracts/changes/PR-LINK-SAME.md), so a pull request
    # linked under several key epochs counts once; the keys above come from rows of that condition already
    statement = f"{watch._UNTOLD_COUNT}{same.counted('l')}"
    params: dict[str, object] = {"wg": wg_id, "bound": bound}
    if person is not None:
        from agent_hub.tasks.people import PERSON_SQL  # noqa: PLC0415 - the task area imports this area's readers

        statement += f" AND coalesce(l.assignee_id, {PERSON_SQL}) = %(person)s"
        params["person"] = person
    found = connection.execute(statement, params)
    return int(cast(tuple[int], found.fetchone())[0])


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
) -> tuple[bool, dict[str, Any]]:
    """A person links a pull request to a task (module docstring): `(created, pr_link_row)`; with `by_person` (the
    feature `pulls_stale_by_person`) the row also carries the link's responsible person (`person_id`), as a row of the
    list does, so a client shows the new link with the hub's person at once."""
    created, row = _link(
        connection, user, wg_id, epoch=epoch, tag=tag, sealed=sealed, task_id=task_id, now=now, effects=effects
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
) -> tuple[bool, dict[str, Any]]:
    """`link_by_user` without the person."""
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
) -> None:
    """Remove a person's link (module docstring)."""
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
    connection.execute("DELETE FROM hub.pr_link WHERE wg_id = %s AND epoch = %s AND tag = %s", (wg_id, epoch, tag))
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
) -> dict[str, Any]:
    """Set the responsible person of a link by hand, or return it to its task's with None (module docstring):
    `{assignee_id}` as stored now, with `by_person` (the feature `pulls_stale_by_person`) also the link's responsible
    person now (`person_id`, `responsible_sql`). `task:write` in the workgroup is checked by the route; the person is
    checked as a task's (`check_assignee`, an active user member of the organization)."""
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
