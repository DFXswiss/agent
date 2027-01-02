"""Atomic appends to a membership log (`POST /v1/orgs/{org}/log`, 03-api.md section 4.3; 04-crypto.md 4.7, 5.10, 6.1).

`append_batch` runs inside the caller's transaction, under `SELECT ... FOR UPDATE` of the org row, in this order:

1. the org exists (`404 not_found`);
2. every entry is authored by the appending principal (`403 forbidden`: a client never submits entries of others;
   `authored`: an own-identity agent appends entries `by` itself, and a `genesis`/`accept` of its user that carries
   it as the `agent` member, ADR-082), `expected_seq` is the current head + 1 (`409 seq_conflict`,
   `detail.expected_seq` only for members);
3. `device_assign`/`device_assign_org` with `platform_seq` only for an org with platform access (`403
   platform_access_denied`, ADR-026; the hub reads the access from the verified platform log);
4. L1-L8 before every entry against the hub's own verified log, the rotation obligation (the hub computes R itself,
   `409 rotation_required`) and W3 for every wrap plus the distribution of every new epoch (`agent_hub.log.batch`),
   with `now` (invitation expiry, certification validity), the decertified platform devices excluded and the support
   roster of the verified platform log (wraps to support persons, ADR-096; read after the org row lock, which
   the job `support.tell_people` takes as well after a role ended, so it sees what a batch before it stored);
5. `accept` of a user: `pub` is the appender's registered identity (`log_accept`) and the invitation is not bound to
   another registered user (`409 invite_registered`, 04-crypto.md section 5.2a); the invitation (of a user or a device)
   is marked used, its package deleted and the use audited (`invite.use`); `support_grant`/`support_revoke` (ADR-096):
   the org's admins, the releasing user and (for a grant) the support persons are notified (`support.release`), and a
   revocation deletes the workgroup's wraps of support persons; `admit` and `device_assign`: the hub checks
   of `agent_hub.orgs.admit` (registered identity, `409 peer_outdated`), and each admitted user is notified
   (`org.admitted`);
6. storage: the entries (`membership_entry`), the projections (`agent_hub.orgs.projection`), the wraps, the deletion
   of the wraps of removed principals in this org, the head, `platform_access` and `rotation_pending` of the org and
   one audit row `log.<type>` per entry, appended after the last entry, `AUDIT_ROWS` at a time (`persist_range`); a
   batch after which other users are admins lets who can merge the org's held pull requests outside the core
   repositories follow (`agent_hub.records.outside_follow.follow`);
6a. a batch that assigns a device to the whole organization, or that adds a device (other than by its own `accept`)
   to an org that has such an assignment, only when every active device of the org after the batch reports the
   feature `log.org_assign` on its live channel (`409 peer_outdated`, ADR-075 §5: older runners cannot read the new
   entries); likewise `log.support` for the support release (ADR-096), `log.trust` for `trust` (ADR-082 section 9.1
   as amended) and `log.agents_alongside` for a batch that adds an agent `alongside` or adds a device to an org whose
   log holds such an entry (ADR-432), and `log.agent_access` for the kind of access of an agent (ADR-4880);
6b. a batch in which a platform device joins by itself (ADR-471), or that adds a device (other than by its own
   `accept`) to an org whose log holds such a join, only when every active device of the org after the batch reports
   `log.platform_join` (`409 peer_outdated`: older runners refuse the entry);
7. the events of the batch through `agent_hub.events.store.append_events` (E1-E9 against the log after the batch,
   after its epochs are stored so that E6 sees the new rotation time).

The verified log after the batch is cached (`logs.remember`) only after the commit, by `publish_append` of the
routes: a batch that is rolled back (also one of several orgs in one transaction) never leaves a cached state (E-19).

Refusals of the log rules keep their codes (03-api.md section 11). Other areas append through `append_batch` with an
`extra` step that runs in the same transaction (HUB-11 stores the invitation package with its `invite` entry, HUB-08
appends the device `accept` of an enrollment). The browser route and the batches of an agent confirmation or conversion
(`agent_hub.agents.identity.apply_batches`) refuse `invite`/`invite_revoke` entries (they exist only together with
their invitation row, `POST /v1/orgs/{org}/invites`) and device `accept` entries (`browser_refuses`, decision HUB-05).
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import orchestrator
from agent_hub.agents.notify import account_change
from agent_hub.audit.chain import AuditRow, append_audits
from agent_hub.audit.invites import audit_invite_use
from agent_hub.crypto.encoding import b64u_decode, canonical
from agent_hub.crypto.errors import CryptoError
from agent_hub.device.features import (
    LOG_AGENT_ACCESS,
    LOG_AGENT_CHAIN,
    LOG_AGENTS_ALONGSIDE,
    LOG_ORG_ASSIGN,
    LOG_PLATFORM_JOIN,
    LOG_SUPPORT,
    LOG_TRUST,
    outdated_devices,
)
from agent_hub.errors import ERROR_STATUSES, HubError
from agent_hub.events.store import StoredEvent, append_events
from agent_hub.log.batch import BatchResult, check_batch
from agent_hub.log.entries import Head, entry_hash
from agent_hub.log.platform import PlatformState
from agent_hub.log.state import DEVICE, USER, WG, OrgState
from agent_hub.log.verify import VerifiedLog, platform_join
from agent_hub.notifications.rules import Notification
from agent_hub.orgs import logs, projection
from agent_hub.orgs.admit import MAX_DETAIL_DEVICES, admitted_notices, check_admits
from agent_hub.records import outside_hold
from agent_hub.support import notify as support_notify
from agent_hub.support import store as support

Connection = psycopg.Connection[Any]
Body = dict[str, Any]
CRYPTO_FALLBACK = {"log_fork": "header_invalid"}
INVITE_TYPES = frozenset({"invite", "invite_revoke"})
AUDIT_ROWS = 50
"""Audit rows of a batch per append at most (`persist_range`), so that each statement stays short (ADR-1191) whatever
the number of entries (a request has at most 1,000). Measured while the audit had an index of its hashes (until
ADR-3022), where each row wrote to a random page: 200 rows read more than 100 pages from the disk and took up to 123.9
ms (inventory V-PR2943)."""


def browser_refuses(body: object) -> bool:
    """Entries a browser or an agent confirmation never appends: `invite`/`invite_revoke` (only with their invitation
    row, HUB-11) and a device `accept` (only through the enrollment of the device, HUB-08). A body without a string
    `type` is left to the log rules (`header_invalid`)."""
    kind = body.get("type") if isinstance(body, dict) else None
    if not isinstance(kind, str):
        return False
    return kind in INVITE_TYPES or (kind == "accept" and cast(dict[str, Any], body).get("kind") != "user")


AGENT_APPENDER = "agent"


@dataclass(frozen=True)
class Appender:
    """The cryptographic actor that appends: a user (browser session, or an agent that signs with its user's
    identity), a device, or an own-identity agent (`kind` `agent`, `user` its user; ADR-082 section 1). Audit rows name
    the user of an agent (`actor_kind`, `actor_id`; the agent ID is in `audit.agent_id`)."""

    id: str
    kind: str
    user: str | None = None

    @property
    def actor_kind(self) -> str:
        return "user" if self.kind == AGENT_APPENDER else self.kind

    @property
    def actor_id(self) -> str:
        return self.user if self.kind == AGENT_APPENDER and self.user is not None else self.id


@dataclass(frozen=True)
class AppendResult:
    """What an append stored; the route publishes the live frames from it after the commit."""

    org_id: UUID
    head: Head
    log: VerifiedLog
    batch: BatchResult
    events: list[StoredEvent]
    replayed: bool = False
    users: frozenset[str] = field(default_factory=frozenset)
    """Active user members after the batch (receivers of `log`)."""
    devices: frozenset[str] = field(default_factory=frozenset)
    """Active devices after the batch (receivers of the `log` hint)."""
    notices: list[Notification] = field(default_factory=list)
    """Account notifications of the batch (an agent changed roles or access, KOR-24), published after the commit."""
    revoked: list[tuple[UUID, UUID]] = field(default_factory=list)
    """`(user, agent)` of the session orchestrators the batch made unfit (another user member of a private
    organization, ADR-082 section 9.6); their streams are closed after the commit."""
    hints: list[tuple[UUID, UUID]] = field(default_factory=list)
    """`(device, session)` of those orchestrators: the hint `session.orchestrator` after the commit."""
    holds_moved: bool = False
    """Another admin than before changed who can merge a held pull request (`outside_follow.follow`); the frame `pulls`
    after the commit."""
    admins_changed: bool = False
    """Other users are admins after the batch: the job that lets the holds follow is woken after the commit, whether or
    not the batch moved one itself, since it passes over a row another transaction holds."""


Extra = Callable[[Connection, AppendResult], None]


ROLE_CHANGES = frozenset({"role", "remove", "grant", "ungrant", "admit"})
"""Entry types that change who may do what; taken by an agent they notify its user (ADR-056 §5)."""


def hub_error(error: CryptoError) -> HubError:
    """The API refusal of a crypto/log refusal (the codes are the same; reader-only codes become their hub form)."""
    code = CRYPTO_FALLBACK.get(error.code, error.code)
    return HubError(code if code in ERROR_STATUSES else "request_invalid")


def _body(entry: object) -> Body | None:
    if isinstance(entry, dict) and isinstance(entry.get("body"), dict):
        return cast(Body, entry["body"])
    return None


def authored(body: Body, appender: Appender) -> bool:
    """Whether the entry is the appender's: `by` is the appender, or - for an own-identity agent - a `genesis` or
    `accept` of its user that carries this agent as the `agent` member (signed by the agent's key, ADR-082 §1)."""
    if body.get("by") == appender.id:
        return True
    member = body.get("agent")
    return (
        appender.kind == AGENT_APPENDER
        and body.get("type") in ("genesis", "accept")
        and body.get("by") == appender.user
        and isinstance(member, dict)
        and member.get("id") == appender.id
    )


def require_authored(entries: Sequence[object], appender: Appender) -> None:
    """Every (well-formed) entry is the appender's (`authored`); malformed entries are left to the format check."""
    for entry in entries:
        body = _body(entry)
        if body is not None and not authored(body, appender):
            raise HubError("forbidden")


def _target(body: Body) -> tuple[str | None, str | None, str | None, str | None]:
    """`(wg, device, target_kind, target_id)` of an entry for its audit row."""
    kind = body["type"]
    if kind in ("device_assign", "device_unassign", "device_assign_org", "device_unassign_org"):
        return body.get("wg"), body["device"], "device", body["device"]
    if kind == "rotate":
        return (body["scope_id"] if body["scope"] == WG else None), None, "scope", body["scope_id"]
    if kind in ("wg_create", "wg_archive", "support_grant", "support_revoke"):
        return body["wg"], None, "wg", body["wg"]
    if kind in ("invite", "invite_revoke", "accept"):
        return None, None, "invite", body["invite_id"]
    if kind == "genesis":
        return body["default_wg"], None, "org", body["org"]
    return body.get("wg"), None, "principal", body["subject"]


def _audit_row(org: UUID, body: Body, appender: Appender, now: datetime) -> AuditRow:
    """The audit row `log.<type>` of a stored entry."""
    wg, device, target_kind, target_id = _target(body)
    return AuditRow(
        at=now,
        actor_kind=appender.actor_kind,
        actor_id=UUID(appender.actor_id),
        action=f"log.{body['type']}",
        result="ok",
        org_id=org,
        wg_id=None if wg is None else UUID(wg),
        device_id=None if device is None else UUID(device),
        target_kind=target_kind,
        target_id=target_id,
        detail={"seq": body["seq"]},
    )


def _subject(body: Body) -> str | None:
    found = body.get("subject", body.get("device"))
    return None if found is None else str(found)


def _store_wraps(connection: Connection, batch: BatchResult, wraps: Sequence[object], by: str, now: datetime) -> None:
    for slot, wrap in zip(batch.wraps, wraps, strict=True):
        data = cast(dict[str, Any], wrap)
        connection.execute(
            "INSERT INTO hub.key_wrap (scope, scope_id, epoch, recipient_id, wrap, wrapped_by, sig, created_at)"
            " VALUES (%s, %s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
            (
                slot.scope,
                slot.scope_id,
                slot.epoch,
                slot.recipient,
                b64u_decode(data["wrap"]),
                by,
                b64u_decode(data["sig"]),
                now,
            ),
        )


def delete_wraps_of(connection: Connection, state: OrgState, principal: str) -> None:
    """Delete the wraps of the org's scopes stored for a removed principal (02-data-model.md section 2.2)."""
    connection.execute(
        "DELETE FROM hub.key_wrap WHERE recipient_id = %s"
        " AND ((scope = 'org' AND scope_id = %s) OR (scope = 'wg' AND scope_id = ANY(%s::uuid[])))",
        (principal, state.org, sorted(state.workgroups)),
    )


def removed(before: OrgState | None, after: OrgState) -> list[str]:
    """The principals active before an entry and no longer after it, sorted."""
    if before is None:
        return []
    return sorted(p.id for p in before.principals.values() if p.active and not after.principals[p.id].active)


def _accepts(connection: Connection, org: UUID, bodies: Sequence[Body], appender: Appender, now: datetime) -> None:
    for body in bodies:
        if body["type"] != "accept":
            continue
        if body["kind"] == USER:
            identity = logs.identity_keys(connection, appender.actor_id)
            pub = cast(dict[str, str], body["pub"])
            if identity != (pub["kem"], pub["sig"]):
                raise HubError("log_accept")
            row = connection.execute(
                "SELECT registered_user FROM hub.invite WHERE id = %s AND org_id = %s FOR UPDATE",
                (body["invite_id"], org),
            ).fetchone()
            if row is not None and row[0] is not None and str(row[0]) != appender.actor_id:
                raise HubError("invite_registered")
        connection.execute(
            "UPDATE hub.invite SET used_at = %s, used_by = %s, package_ct = NULL WHERE id = %s AND org_id = %s",
            (now, body["subject"], body["invite_id"], org),
        )
        device = body["kind"] != USER
        audit_invite_use(
            connection,
            invite_id=str(body["invite_id"]),
            kind="device" if device else "user",
            actor_kind=appender.actor_kind,
            actor_id=UUID(appender.actor_id),
            at=now,
            org_id=org,
            device_id=UUID(str(body["subject"])) if device else None,
        )


def members(state: OrgState) -> tuple[frozenset[str], frozenset[str]]:
    """Active users and active devices of the org."""
    active = [p for p in state.principals.values() if p.active]
    return (
        frozenset(p.id for p in active if p.kind == USER),
        frozenset(p.id for p in active if p.kind == DEVICE),
    )


def admins_of(state: OrgState) -> frozenset[str]:
    """The active users of the org with the role `admin`: whose pull requests the hub merges by itself
    (`agent_hub.automerge.admins`)."""
    return frozenset(p.id for p in state.principals.values() if p.active and p.kind == USER and p.role == "admin")


def wants_platform_device(entries: Sequence[object]) -> bool:
    """The batch assigns a platform device (`device_assign` or `device_assign_org` with `platform_seq`)."""
    return any(
        (body := _body(entry)) is not None
        and body.get("type") in ("device_assign", "device_assign_org")
        and "platform_seq" in body
        for entry in entries
    )


def require_org_assign_feature(
    connection: Connection, before: OrgState, after: OrgState, bodies: Sequence[Body]
) -> None:
    """Step 6a of the module docstring: `409 peer_outdated` (with `detail.devices`) unless every active device has
    announced `log.org_assign` (`agent_hub.device.features`).

    Checked only when the batch adds an assignment to the organization or adds a device other than by its own
    `accept` (an enrolling runner verifies the served log, the new entries included, before it accepts, so an older
    one refuses to enroll by itself). Removals and owed rotations are never blocked."""
    if not after.org_assignments:
        return
    accepted = {str(body["subject"]) for body in bodies if body["type"] == "accept" and body.get("kind") == DEVICE}
    devices = members(after)[1] - accepted
    added_org = set(after.org_assignments) - set(before.org_assignments)
    if not added_org and devices <= members(before)[1]:
        return
    outdated = outdated_devices(connection, devices, LOG_ORG_ASSIGN)
    if outdated:
        raise HubError("peer_outdated", detail={"devices": outdated[:MAX_DETAIL_DEVICES]})


def _joins(log: VerifiedLog, first: int = 1) -> list[int]:
    """The `seq` of every entry from `first` on that is a platform device joining by itself (ADR-471)."""
    return [
        seq
        for seq in range(max(first, 1), log.head.seq + 1)
        if platform_join(log.states[seq - 1], cast(Body, log.entries[seq]["body"]))
    ]


def require_platform_join_feature(connection: Connection, before: VerifiedLog, after: VerifiedLog) -> None:
    """ADR-471: `409 peer_outdated` (with `detail.devices`) for a batch with a platform device's own join while an
    active device of the org (the joining one included) has not announced `log.platform_join`, and for a batch that
    adds a device (other than by its own `accept`) to an org whose log already holds such a join: an older runner
    would refuse the entry (`log_signature`)."""
    added = _joins(after, before.head.seq + 1)
    if not added and not _joins(before):
        return
    accepted = {
        str(cast(Body, after.entries[seq]["body"])["subject"])
        for seq in range(before.head.seq + 1, after.head.seq + 1)
        if cast(Body, after.entries[seq]["body"])["type"] == "accept"
        and cast(Body, after.entries[seq]["body"]).get("kind") == DEVICE
    }
    devices = members(after.state)[1] - accepted
    if not added:
        devices -= members(before.state)[1]
    outdated = outdated_devices(connection, devices, LOG_PLATFORM_JOIN)
    if outdated:
        raise HubError("peer_outdated", detail={"devices": outdated[:MAX_DETAIL_DEVICES]})


SUPPORT_TYPES = frozenset({"support_grant", "support_revoke"})
TRUST_TYPES = frozenset({"trust"})


def trust_entry(body: object) -> bool:
    """Whether an entry's body is the person's confirmation of an organization (`trust`, ADR-082 section 9.1), which
    the log route refuses to an agent paired to a session (ADR-1528 section 3)."""
    found = body.get("type") if isinstance(body, dict) else None
    return isinstance(found, str) and found in TRUST_TYPES


def require_support_feature(
    connection: Connection, before: VerifiedLog, after: VerifiedLog, bodies: Sequence[Body]
) -> None:
    """ADR-096: `409 peer_outdated` (with `detail.devices`) for a batch with a support entry while an active device of
    the org has not announced `log.support`, and for a batch that adds a device (other than by its own `accept`) to an
    org whose log already holds one: an older runner would stop at the unknown entry type. The same for `trust` and
    `log.trust` (ADR-082 section 9.1 as amended)."""
    for types, feature in ((SUPPORT_TYPES, LOG_SUPPORT), (TRUST_TYPES, LOG_TRUST)):
        _require_entry_feature(connection, before, after, bodies, types=types, feature=feature)


def _require_entry_feature(
    connection: Connection,
    before: VerifiedLog,
    after: VerifiedLog,
    bodies: Sequence[Body],
    *,
    types: frozenset[str],
    feature: str,
) -> None:
    if not any(cast(Body, entry["body"])["type"] in types for entry in after.entries):
        return
    accepted = {str(body["subject"]) for body in bodies if body["type"] == "accept" and body.get("kind") == DEVICE}
    devices = members(after.state)[1] - accepted
    if not any(body["type"] in types for body in bodies):
        devices -= members(before.state)[1]
    outdated = outdated_devices(connection, devices, feature)
    if outdated:
        raise HubError("peer_outdated", detail={"devices": outdated[:MAX_DETAIL_DEVICES]})


def alongside(body: Body) -> bool:
    """An `agent_add`, or a `genesis`/`accept` with an `agent` member, that adds its agent `alongside` (ADR-432)."""
    if body["type"] == "agent_add":
        return body.get("alongside") is True
    member = body.get("agent") if body["type"] in ("genesis", "accept") else None
    return isinstance(member, dict) and member.get("alongside") is True


def require_alongside(entries: Sequence[object]) -> None:
    """ADR-432: a client adds a new agent only `alongside` (`409 client_outdated` otherwise): the hub no longer revokes
    a user's other agents when one is added, so an entry that would replace them in the log is refused. Checked by
    `append_batch` for every batch, and before it by the routes that take entries from a client (`POST /v1/orgs`,
    `POST /v1/orgs/{org}/log`, the confirmation batches); the log rules themselves keep reading the older form."""
    for entry in entries:
        body = _body(entry)
        if body is None:
            continue
        adds = body.get("type") == "agent_add" or (body.get("type") in ("genesis", "accept") and "agent" in body)
        if adds and not alongside(body):
            raise HubError("client_outdated")


def require_alongside_feature(
    connection: Connection, before: VerifiedLog | None, after: VerifiedLog, bodies: Sequence[Body]
) -> None:
    """ADR-432: `409 peer_outdated` (with `detail.devices`) for a batch that adds an agent `alongside` while an active
    device of the org has not announced `log.agents_alongside`, and for a batch that adds a device (other than by its
    own `accept`) to an org whose log already holds such an entry: an older runner would stop at the unknown member."""
    _require_feature_of(connection, before, after, bodies, holds=alongside, feature=LOG_AGENTS_ALONGSIDE)


def states_access(body: Body) -> bool:
    """An entry that states the kind of access of an agent (ADR-4880): `agent_access`, or an entry that adds its agent
    with `access`."""
    if body["type"] in ("agent_access", "agent_add"):
        return "access" in body
    member = body.get("agent") if body["type"] in ("genesis", "accept") else None
    return isinstance(member, dict) and "access" in member


def require_agent_access_feature(
    connection: Connection, before: VerifiedLog | None, after: VerifiedLog, bodies: Sequence[Body]
) -> None:
    """ADR-4880: the same refusal (`409 peer_outdated`) for the kind of access of an agent and `log.agent_access`: an
    older runner would stop at the unknown member or entry type."""
    _require_feature_of(connection, before, after, bodies, holds=states_access, feature=LOG_AGENT_ACCESS)


def holds_chain(body: Body) -> bool:
    """An entry that adds an agent another agent of the same user confirmed (ADR-5003)."""
    member = (
        body if body["type"] == "agent_add" else body.get("agent") if body["type"] in ("genesis", "accept") else None
    )
    return isinstance(member, dict) and "chain" in member


def require_agent_chain_feature(
    connection: Connection, before: VerifiedLog | None, after: VerifiedLog, bodies: Sequence[Body]
) -> None:
    """ADR-5003: the same refusal (`409 peer_outdated`) for the chain of an agent and `log.agent_chain`."""
    _require_feature_of(connection, before, after, bodies, holds=holds_chain, feature=LOG_AGENT_CHAIN)


def _require_feature_of(
    connection: Connection,
    before: VerifiedLog | None,
    after: VerifiedLog,
    bodies: Sequence[Body],
    *,
    holds: Callable[[Body], bool],
    feature: str,
) -> None:
    if not any(holds(cast(Body, entry["body"])) for entry in after.entries):
        return
    accepted = {str(body["subject"]) for body in bodies if body["type"] == "accept" and body.get("kind") == DEVICE}
    devices = members(after.state)[1] - accepted
    if not any(holds(body) for body in bodies) and before is not None:
        devices -= members(before.state)[1]
    outdated = outdated_devices(connection, devices, feature)
    if outdated:
        raise HubError("peer_outdated", detail={"devices": outdated[:MAX_DETAIL_DEVICES]})


def check(
    log: VerifiedLog | None,
    entries: Sequence[object],
    wraps: Sequence[object],
    *,
    appender: Appender,
    platform: PlatformState | None,
    now: datetime,
    access: bool,
    founder: str = "",
) -> BatchResult:
    """`agent_hub.log.batch.check_batch` with the hub's parameters; refusals as `HubError`."""
    excluded = frozenset() if platform is None or log is None else platform.excluded(log.state)
    try:
        return check_batch(
            log,
            entries,
            wraps,
            wrapped_by=appender.id,
            founder=founder,
            platform=platform,
            now=now,
            platform_access=access,
            excluded=excluded,
            roster=support.roster(platform),
        )
    except CryptoError as error:
        raise hub_error(error) from None


def store_batch_events(
    connection: Connection,
    events: Sequence[object],
    log: VerifiedLog,
    *,
    root_key: bytes,
    author: str,
    now: datetime,
) -> list[StoredEvent]:
    """The batch's events through the events area, checked against the log after the batch (refusals as `HubError`)."""
    return append_events(connection, events, author, now=now, root_key=root_key, logs={log.state.org: log})


def append_batch(
    connection: Connection,
    *,
    org_id: UUID,
    appender: Appender,
    expected_seq: int,
    entries: Sequence[object],
    wraps: Sequence[object],
    events: Sequence[object],
    now: datetime,
    root_key: bytes,
    extra: Extra | None = None,
) -> AppendResult:
    """Check and store one batch atomically (module docstring); the caller commits."""
    org = logs.org_row(connection, org_id, lock=True)
    if org is None:
        raise HubError("not_found")
    require_authored(entries, appender)
    require_alongside(entries)  # ADR-432: for every caller, not only the routes
    platform = logs.platform_state(connection, root_key)
    log = logs.verified_log(connection, org, platform)
    if expected_seq != org.head_seq + 1:
        # the head is disclosed to members only (a non-member learns no more than that the org exists)
        member = log.state.member(appender.id) is not None
        raise HubError("seq_conflict", detail={"expected_seq": org.head_seq + 1} if member else None)
    access = logs.platform_access(org.id, org.private, platform)
    if wants_platform_device(entries) and not access:
        raise HubError("platform_access_denied")
    batch = check(log, entries, wraps, appender=appender, platform=platform, now=now, access=access)
    after = batch.log
    bodies = [cast(Body, entry["body"]) for entry in after.entries[log.head.seq + 1 :]]
    require_org_assign_feature(connection, log.state, after.state, bodies)
    require_support_feature(connection, log, after, bodies)
    require_alongside_feature(connection, log, after, bodies)
    require_agent_access_feature(connection, log, after, bodies)
    require_agent_chain_feature(connection, log, after, bodies)
    require_platform_join_feature(connection, log, after)
    _accepts(connection, org_id, bodies, appender, now)
    excluded = frozenset() if platform is None else platform.excluded(after.state)
    admits = check_admits(connection, after, bodies, excluded)
    persist_range(connection, org_id, batch, first=log.head.seq + 1, wraps=wraps, appender=appender, now=now)
    notices: list[Notification] = admitted_notices(connection, org_id, admits, now)
    notices += support_notify.release_notices(connection, org_id, bodies, UUID(appender.actor_id), now)
    for body in bodies:
        if body["type"] == "support_revoke":
            support.drop_wraps(connection, after.state, str(body["wg"]))
    if appender.actor_kind == "user" and any(body["type"] in ROLE_CHANGES for body in bodies):
        # an agent's role change or removal: the user is told (ADR-056 §5; nothing for a browser session), live after
        # the commit (`publish_append`)
        notices += account_change(connection, UUID(appender.actor_id), "role_changed", now, target=org_id)
    stored = store_batch_events(connection, events, after, root_key=root_key, author=appender.id, now=now)
    projection.update_org(connection, org_id, after, platform, access)
    holds_moved = False
    admins_changed = admins_of(log.state) != admins_of(after.state)
    if admins_changed:
        from agent_hub.records import outside_follow  # noqa: PLC0415 - it imports the merging area, which imports this

        outside_follow.follow(connection, org_id)
        holds_moved = bool(outside_hold.moved(connection))
    revoked = orchestrator.revoke_unfit(connection, now, org=org_id)
    hints = orchestrator.session_hints(connection, [agent for _user, agent in revoked])
    users, devices = members(after.state)
    result = AppendResult(
        org_id,
        after.head,
        after,
        batch,
        stored,
        users=users,
        devices=devices,
        notices=notices,
        revoked=revoked,
        hints=hints,
        holds_moved=holds_moved,
        admins_changed=admins_changed,
    )
    if extra is not None:
        extra(connection, result)
    return result


def persist_range(
    connection: Connection,
    org: UUID,
    batch: BatchResult,
    *,
    first: int,
    wraps: Sequence[object],
    appender: Appender,
    now: datetime,
) -> None:
    """Store the entries `first..head` of the batch with their projections, then their audit rows, then its wraps. The
    audit rows wait for the last entry, so the batch holds the global audit lock only from there to its commit, not
    while it writes its entries (ADR-1191); a batch with an `accept` holds it from its `invite.use` row (`_accepts`).
    They are appended `AUDIT_ROWS` at a time in this one transaction: the lock stays held between the steps, so no
    other row comes between them."""
    log = batch.log
    audited: list[AuditRow] = []
    for seq in range(first, log.head.seq + 1):
        entry = log.entries[seq]
        body = cast(Body, entry["body"])
        connection.execute(
            "INSERT INTO hub.membership_entry (org_id, seq, entry_text, entry_hash, type, by_id, subject_id,"
            " received_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                org,
                seq,
                canonical(entry).decode("ascii"),
                entry_hash(entry),
                body["type"],
                body["by"],
                _subject(body),
                now,
            ),
        )
        before = log.states[seq - 1] if seq > 0 else None
        projection.project_entry(connection, org, before, log.states[seq], seq=seq, at=now)
        for principal in removed(before, log.states[seq]):
            # the subject of a `remove`, an agent removed with its user and an agent replaced by `agent_add`
            delete_wraps_of(connection, log.states[seq], principal)
        audited.append(_audit_row(org, body, appender, now))
    for start in range(0, len(audited), AUDIT_ROWS):
        append_audits(connection, audited[start : start + AUDIT_ROWS])
    _store_wraps(connection, batch, wraps, appender.id, now)
