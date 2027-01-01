"""The platform log at the hub (03-api.md section 4.3, 04-crypto.md sections 4.8 and 6.2, ADR-023, ADR-026).

The hub stores the platform log in `hub.platform_entry` and **only verifies** it: every entry must be signed by the
platform root key of the configuration (`AGENT_HUB_PLATFORM_ROOT_KEY`); the hub holds no key that could extend the
log. `append` runs under the advisory lock `PLATFORM_LOG_LOCK` (one appender at a time), checks `expected_seq`
against the stored head (`409 seq_conflict` with `detail.expected_seq`), verifies the batch with P1-P4 and the type
rules of `agent_hub.log.platform` on top of the verified stored log, applies the hub's own rules
(`agent_hub.platform.rules`: invitation lifetimes of ADR-005, known organizations, unique invitation IDs across platform
and org invitations, device IDs, the features of the runners), inserts the rows and updates the projections
(`agent_hub.platform.projection`) and the audit chain in the same transaction. The support roster (ADR-096) is
projected from the verified state after the batch (`agent_hub.support.store.sync_people`); when a person joined or left,
the admins of every org with an active release are notified (`support.people`, also an audit row of that org), and the
rotations the releases now owe are added to those orgs' `rotation_pending` under their row locks, in org order.

A batch is stored as a whole (ADR-1191): its rules are read, and its rows, projections and audit rows written, in a
number of statements that does not grow with its entries. Before, each invitation took six statements, and a batch of
500 of them 3,007 and about nine tenths of the request's time. The first entry that fails still decides the refusal,
whether the log's verification or a rule of the hub refuses it. The two signatures of a device's enrollment are verified
when it enrolls (`POST /v1/device/enroll`) and not again by the certification that repeats them
(`agent_hub.platform.enrollments.verified_before`); any other certification is checked whole.

Lock order of the transaction: `PLATFORM_LOG_LOCK`, the rows of the organizations, those of the agents, and last the
audit lock, which every writer of the chain waits for; so an append waits for no row while it holds that one.

Stored entries were verified when they were appended; the batch is verified on top of the verified state of the stored
log (`agent_hub.orgs.logs.platform_state`, kept per process at its head), and the route keeps the state after the batch
once the transaction committed (`agent_hub.orgs.logs.PLATFORM_LOGS`), so the next reader verifies nothing (ADR-1300).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub import collector
from agent_hub.agents import orchestrator
from agent_hub.audit.chain import AuditRow, append_audits, held, hold
from agent_hub.audit.invites import invite_use_row
from agent_hub.crypto.encoding import b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import ERROR_STATUSES, HubError
from agent_hub.log.entries import Head
from agent_hub.log.platform import AppliedEntry, PlatformState, apply_batch
from agent_hub.notifications.rules import Notification
from agent_hub.orgs import logs as org_logs
from agent_hub.platform import enrollments, projection, rules
from agent_hub.support import notify as support_notify
from agent_hub.support import store as support

PLATFORM_LOG_LOCK = 742180102
"""Advisory lock of platform-log appends (next to the migration lock 742180100 and the audit lock 742180101)."""
SUBJECT_FIELDS = ("device", "subject", "org")
# Codes of the log layer that are client-only (03-api.md section 11) and the hub's answer instead.
HUB_CODES = {"platform_root_mismatch": "log_genesis"}


@dataclass(frozen=True)
class AppendResult:
    """The new head, the verified state at it and the appended entries (`seq`, body) in order."""

    head: Head
    state: PlatformState
    appended: tuple[tuple[int, dict[str, object]], ...]
    decertified: tuple[str, ...] = field(default=())
    revoked: tuple[tuple[UUID, UUID], ...] = field(default=())
    """`(user, agent)` of the session orchestrators on a decertified device (ADR-082 section 9.6)."""
    hints: tuple[tuple[UUID, UUID], ...] = field(default=())
    """`(device, session)` of those orchestrators: the hint `session.orchestrator` after the commit."""
    notices: tuple[Notification, ...] = field(default=())
    """`support.people` rows to publish after the commit (ADR-096)."""


def hub_error(error: CryptoError, pointer: str | None = None) -> HubError:
    """The API refusal for a refusal of the log layer (with the pointer of the offending entry)."""
    code = HUB_CODES.get(error.code, error.code)
    if code not in ERROR_STATUSES:  # every code of the platform verifier is listed; fail closed otherwise
        code = "request_invalid"
    return HubError(code, detail=None if pointer is None else {"pointers": [pointer]})


def stored_head(connection: psycopg.Connection[Any]) -> Head | None:
    """`(seq, hash)` of the last stored entry, None for an empty log."""
    row = connection.execute("SELECT seq, entry_hash FROM hub.platform_entry ORDER BY seq DESC LIMIT 1").fetchone()
    return None if row is None else Head(int(row[0]), str(row[1]))


def stored_entries(
    connection: psycopg.Connection[Any], after: int = -1, limit: int | None = None
) -> list[tuple[int, dict[str, object]]]:
    """`(seq, entry)` of the stored entries after `after`, ascending (at most `limit`)."""
    query = "SELECT seq, entry_text FROM hub.platform_entry WHERE seq > %s ORDER BY seq"
    params: tuple[object, ...] = (after,)
    if limit is not None:
        query += " LIMIT %s"
        params = (after, limit)
    return [(int(seq), cast(dict[str, object], json.loads(text))) for seq, text in connection.execute(query, params)]


def _subject(body: dict[str, object]) -> UUID | None:
    for name in SUBJECT_FIELDS:
        if name in body:
            return UUID(cast(str, body[name]))
    return None


def append(
    connection: psycopg.Connection[Any],
    root: bytes,
    expected_seq: int,
    entries: Sequence[object],
    now: datetime,
) -> AppendResult:
    """Append a root-signed batch inside the connection's open transaction (all or nothing)."""
    if not entries:
        raise HubError("log_empty")
    connection.execute("SELECT pg_catalog.pg_advisory_xact_lock(%s)", (PLATFORM_LOG_LOCK,))
    before = org_logs.platform_state(connection, root)
    next_seq = 0 if before is None else before.seq + 1
    if expected_seq != next_seq:
        raise HubError("seq_conflict", detail={"expected_seq": next_seq})
    with collector.PAUSE:  # a batch makes tens of thousands of small objects without a cycle (ADR-1191)
        return _append(connection, before, root, entries, now)


def _append(
    connection: psycopg.Connection[Any],
    before: PlatformState | None,
    root: bytes,
    entries: Sequence[object],
    now: datetime,
) -> AppendResult:
    """`append` under its lock, on top of the verified state `before` the batch."""
    known = enrollments.verified_before(connection, entries)
    state, verified, refused = apply_batch(before, entries, b64u_encode(root), known)
    bodies = [item.body for item in verified]
    rules.check(connection, bodies, now)  # an entry before the refused one may break a rule: it decides then
    if refused is not None:
        raise hub_error(refused, f"/entries/{len(verified)}")
    final = cast(PlatformState, state)  # `entries` is not empty and all of them verified
    appended = [(item.seq, item.body) for item in verified]
    decertified = [cast(str, body["device"]) for body in bodies if body["type"] == "device_decertify"]
    revoked: list[tuple[UUID, UUID]] = []
    with held(connection):
        # the database writes what it was sent while the hub prepares the audit rows, kept for the append at the end
        with connection.pipeline():
            _insert(connection, verified, now)
            projection.project(connection, appended, now)
            for seq, body in appended:
                for row in _audit_rows(body, seq, now):
                    hold(connection, row)
        projection.mark_lost_access(connection, before, bodies)
        if decertified:
            projection.mark_rotation_pending(connection, decertified)
        notices, told = _support_changes(connection, final, now)
        if decertified:  # its audit rows take the audit lock: after every row of an organization (module docstring)
            revoked = orchestrator.revoke_unfit(connection, now, decertified=decertified)
        append_audits(connection, told)  # behind the kept ones, where no revocation has appended those already
    return AppendResult(
        head=final.head_value(),
        state=final,
        appended=tuple(appended),
        decertified=tuple(decertified),
        revoked=tuple(revoked),
        hints=tuple(orchestrator.session_hints(connection, [agent for _user, agent in revoked])),
        notices=tuple(notices),
    )


def _insert(connection: psycopg.Connection[Any], verified: Sequence[AppliedEntry], now: datetime) -> None:
    connection.execute(
        "INSERT INTO hub.platform_entry (seq, entry_text, entry_hash, type, subject_id, received_at)"
        " SELECT k.seq, k.text, k.hash, k.type, k.subject, %s"
        " FROM unnest(%b::integer[], %b::text[], %b::text[], %b::text[], %b::uuid[])"
        " AS k(seq, text, hash, type, subject) ORDER BY k.seq",
        (
            now,
            [item.seq for item in verified],
            [item.text for item in verified],
            [item.hash for item in verified],
            [item.body["type"] for item in verified],
            [_subject(item.body) for item in verified],
        ),
    )


def _support_changes(
    connection: psycopg.Connection[Any], state: PlatformState, now: datetime
) -> tuple[list[Notification], list[AuditRow]]:
    """ADR-096: project the roster; on a change notify the orgs with a release and mark their owed rotations. The
    notifications, and the audit rows of those orgs for the caller to append."""
    joined, left = support.sync_people(connection, state, now)
    if not joined and not left:
        return [], []
    roster = support.roster(state)
    told: list[AuditRow] = []
    orgs = connection.execute("SELECT DISTINCT org_id FROM hub.support_release ORDER BY org_id").fetchall()
    for found in orgs:
        org = org_logs.org_row(connection, UUID(str(found[0])), lock=True)
        if org is None:  # a release row without its org (a damaged table): nothing to rotate
            continue
        log = org_logs.verified_log(connection, org, state)
        support.merge_pending(connection, org.id, support.owed(connection, log.state, roster))
        told += [
            AuditRow(
                at=now,
                actor_kind="operator",
                action="support.people",
                result="ok",
                org_id=org.id,
                target_kind="user",
                target_id=user,
                detail={"change": change},
            )
            for change, users in (("joined", joined), ("left", left))
            for user in users
        ]
    return support_notify.people_notices(connection, joined, left, now), told


def _audit_rows(body: dict[str, object], seq: int, now: datetime) -> list[AuditRow]:
    """The audit rows of one appended entry; a certification has three, as it also uses up an invitation."""
    kind = cast(str, body["type"])
    device = UUID(cast(str, body["device"])) if "device" in body else None
    entry = AuditRow(
        at=now,
        actor_kind="operator",
        action=f"platform.{kind}",
        result="ok",
        device_id=device,
        org_id=UUID(cast(str, body["org"])) if "org" in body else None,
        target_kind="platform_entry",
        target_id=str(seq),
        detail={"seq": seq},
    )
    if kind != "device_certify":
        return [entry]
    certified = AuditRow(
        at=now,
        actor_kind="operator",
        action="device.certify",
        result="ok",
        device_id=device,
        target_kind="device",
        target_id=str(device),
        detail={"platform_seq": seq},
    )
    used = invite_use_row(
        invite_id=cast(str, body["invite_id"]),
        kind="device",
        actor_kind="operator",
        actor_id=None,
        at=now,
        device_id=device,
    )
    return [entry, certified, used]
