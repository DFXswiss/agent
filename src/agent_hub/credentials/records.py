"""Credential records at the hub (03-api.md sections 4.8 and 6.1, 02-data-model.md section 2.7, 04-crypto.md 4.4).

The hub stores a record `{header, ct, sig}` as it was sent (`header_text` = canonical header, `ct`, `sig` raw) and sees
only the metadata of 04-crypto.md section 7 (owner, kind, version, epoch). Every write checks, in this order:

1. the record form and the author's signature (`agent_hub.crypto.credential.verify_credential` with the key of the
   expected author: the owner's identity for browser writes and rotations, the key of the owner's own-identity agent
   for its writes and rotations (ADR-082 section 9.5; author = the agent ID), the device key for device writes) -
   `header_invalid`, `non_ascii`, `size_exceeded`, `signature_invalid`;
2. that the header names the owner, kind and author of the request (`header_invalid`) and that `version` is
   `expected_version + 1` (`request_invalid`, pointer `/record/header/version`);
3. under a lock of the owner (writes of one owner are serialised), the epoch: the owner's current `CK` epoch
   (`epoch_stale`);
4. the record ID against the stored record's (`request_invalid`, pointer `/record/header/id`, which no client repeats:
   `check_record_id`), then `expected_version` against the stored version (0 = no record): `409 version_conflict` with
   `detail.expected`. A repeated write of the stored bytes is answered with the stored version (an idempotent retry).
   A new record whose ID is used by another record is `409 id_conflict`. So is a new record of the mission of a user's
   orchestrators
   (`ORCHESTRATOR_KINDS`) whose ID the user ever wrote a credential record under, also a deleted one (`written_before`):
   both count from version 1, so a write based on the deleted document would else replace the one created after it.

**GitHub identities (ADR-078) and subscriptions (ADR-090).** An owner may hold up to `MAX_RECORDS[kind]` records of a
kind in `MULTI_KINDS` (`github`, `claude_subscription`, `openai_subscription`; users: `mailbox`, `personal_rules`);
other kinds are one record per owner. The owner is a user (`owner_kind = user`, sealed under the user's `CK`) or an
organization (`org`). An organization's records are its company `github` records and its further `claude_subscription`
records (ADR-1892), never primary, and of each kind of `ORG_PRIMARY_KINDS` (`openai_subscription`, its subscriptions of
the second agent program, ADR-1882 as amended on 2026-12-21 and 2026-12-24) further ones and at most one primary record,
and its KAS login (`kas`, one primary record, the owner decision of 2026-12-23, `agent_hub.credentials.orgkas`). They
are sealed under the **org credential key** (the `cred` scope of the org, KM-35), whose readers are the org's devices
assigned to a workgroup and, since ADR-1892, its active admins and their agents: the admin who writes a company record
creates the next epoch with every write (`key {epoch, wraps}`: epoch = current + 1, else `409 version_conflict`; one
wrap of that epoch for every reader device, else `request_invalid` with pointer `/key/wraps`; the wraps pass W3 of
`agent_hub.wraps.rules` with the admin as wrapper), and the record carries that epoch. Such a write re-seals no other
record of the organization, so while the organization holds its KAS login whose author is no reader of the
organization's key any more (an admin or admin's agent that left, by the rule of
`agent_hub.wraps.rules.org_cred_readers` with `admins`), the new epoch is refused with `409 conflict` and reason
`org_rotate_first` and nothing is stored (`_new_org_epoch`, ADR-418 as amended on 2026-12-23): a client opens a former
author's record only under the newest epoch it holds, so an admin who stays rotates the key first, which seals that
record again under its own name. A user has at most one **primary** record of each kind (every record of a kind outside
`MULTI_KINDS` is primary). `put_record`, `get_record`, `delete_record` and `list_records` (the endpoints from before)
address user-owned primary records: a create (`expected_version` 0) without a primary record stores a new primary
record, and after the primary record is deleted they answer as if there were no record (no other record is promoted).
`put_record`, `get_record` and `stored_epoch` with `owner_kind` `org` address the organization's primary record of a
kind of `ORG_PRIMARY_KINDS` the same way, for a device that holds the organization's key (the device routes check
`writes_for` and `holds`, the rule of its first-program subscriptions, ADR-1882 amendment of 2026-12-23; any other kind
of an organization is `403 forbidden` for the write).
`put_identity` / `delete_identity` address one record of a kind in `MULTI_KINDS` by its ID (`make_primary` a `github`
record) (`agent_hub.github`, `agent_hub.subscriptions`): a new user `github` record becomes primary only when the user
has no primary record, a new subscription of either program never (ADR-090 section 1: measure only until its owner
switches it on); no endpoint gives a subscription the mark, and a person's loses it when its owner chooses its use
(`unmark`, ADR-1882 as amended on 2026-12-28); the records of each program an owner holds, a person or an
organization, have a limit of their own (`held_subscriptions`, `program_full`); more than `MAX_RECORDS[kind]` records of
one owner are `size_exceeded`. A user's first `mailbox` record becomes primary too (ADR-099 section 2). A
`personal_rules` record of `put_identity` is the user's record for one workgroup (`wg`, ADR-478 section 3) and never
primary: the primary one is the general record of ADR-344 that the endpoints from before address; the audit of a
workgroup record names `wg_id`. A company `github` record may hold a GitHub App (ADR-681): its public part, App ID and
slug, is kept in `github_app` with the version that names it (removed by a version without it, gone with the record) and
shown in the metadata.

**Telegram bot.** A write of the user's `telegram_bot` record names the bot's numeric ID (`bot_id`, the prefix of the
sealed token) in plaintext; it is required for this kind and refused for every other kind (`request_invalid`, pointer
`/bot_id`). `put_record` keeps it in the mirror `hub.telegram_bot_use` in the record's transaction
(`agent_hub.telegram.store.mirror`: one bot per user and one user per claimed bot, `409 id_conflict` with reason
`bot_in_use`; another bot marks the old mirror row `removed_at` and inserts a new one; a new version of the same bot
sets its state `unchecked` again, audited as `telegram.status` by the writer); a repeat of the stored bytes
under another `bot_id` is `request_invalid` (pointer `/bot_id`).

`delete_record` removes the credential row by the existing path (a hard delete: the audit keeps kind and version); the
mirror row of a `telegram_bot` record stays, marked `removed_at` and unclaimed (`telegram.store.remove`: the hub never
deletes that row, E-66). `rotate`
applies a `CK` rotation atomically: the new epoch (current + 1, else `409 version_conflict`), its wraps (W3 of
`agent_hub.wraps.rules`, including the owner's self-wrap) and every stored record re-encrypted under the new epoch by
the owner (same IDs and kinds, `version` + 1; a missing, extra or stale record is `409 version_conflict`). The rotation
must hold every primary record; a non-primary one may be re-encrypted with it (same rules) or left out (it keeps its
epoch until a current client re-seals it, ADR-078 section 1). A refusal of any part leaves everything unchanged. Each
write appends `credential.put` / `credential.delete` / `credential.rotate` to the audit (the first two with
`owner_kind`) and writes the change notices of `agent_hub.credentials.notices`.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal, cast
from uuid import UUID

import psycopg
import psycopg.errors

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.credentials import claims, notices
from agent_hub.credentials.given import KINDS as ADDRESSED
from agent_hub.credentials.given import NONE, Given
from agent_hub.crypto import credential as credential_format
from agent_hub.crypto.encoding import P, b64u_decode, b64u_encode, canonical, format_time, is_b64u, require_keys
from agent_hub.crypto.errors import CryptoError, fail
from agent_hub.crypto.keys import ed25519_verify
from agent_hub.errors import ERROR_STATUSES, HubError
from agent_hub.features import MULTI_AGENT, Switches
from agent_hub.telegram import store as telegram
from agent_hub.wraps.rules import cred_epoch, org_cred_reader_sets, store_wraps

Connection = psycopg.Connection[Any]
KINDS = credential_format.KINDS
ORCHESTRATOR_KINDS = credential_format.ORCHESTRATOR_KINDS
"""The mission of a user's orchestrators, one primary record per document and user: the text, the repositories, the
standing instructions and the state. The routes refuse them to an agent that acts as a session of a task and to every
device (`agent_hub.credentials.routes`)."""
ORCHESTRATOR_STATE = "orchestrator_state"
PROGRAM_KINDS = frozenset({"openai_api_key", "openai_subscription"})
"""The second agent program's kinds (the owner decision of 2026-12-14, condition 3 of decision A): they belong to the
feature `multi_agent` (`agent_hub.features`). While it is off in the hub's environment the routes of this area answer
them like an unknown kind (`kinds_on`), so no record of them is read or written; records stored while it was on stay
stored and are listed and rotated like every record."""
CRED = "cred"
GITHUB = "github"
SUBSCRIPTION = "claude_subscription"
MAILBOX = "mailbox"
PERSONAL_RULES = "personal_rules"
TELEGRAM_BOT = "telegram_bot"
KAS = "kas"
PROGRAM_SUBSCRIPTION = "openai_subscription"
"""The kind of a subscription of the second agent program."""
MULTI_KINDS = frozenset({GITHUB, SUBSCRIPTION, PROGRAM_SUBSCRIPTION, MAILBOX, PERSONAL_RULES})
"""The kinds an owner holds several records of; a rotation may leave out those that are not primary (`rotate`)."""


def kinds_on(switches: Switches) -> frozenset[str]:
    """The kinds the routes of this area take in a hub with `switches`: every kind, without `PROGRAM_KINDS` while the
    feature `multi_agent` is off."""
    return KINDS if switches.enabled(MULTI_AGENT) else KINDS - PROGRAM_KINDS


def device_kinds_on(switches: Switches) -> frozenset[str]:
    """`kinds_on` for the device routes: without the mission of a user's orchestrators, which no device reads or
    writes."""
    return kinds_on(switches) - ORCHESTRATOR_KINDS


USER, ORG = "user", "org"
MAX_GITHUB_RECORDS = 20
"""At most this many `github` records per owner (ADR-078 section 1)."""
MAX_SUBSCRIPTIONS = 200
"""At most this many subscription records per owner and program (`held_subscriptions`), a person's and an
organization's alike and the primary one included (ADR-090 section 1; 40 until 2026-12-04; the second program by the
same rule since the owner order of 2026-12-27, ADR-1882)."""
MAX_MAILBOXES = 200
"""At most this many `mailbox` records per user (ADR-099 section 2; a technical bound, at least `MAX_SUBSCRIPTIONS`)."""
MAX_PERSONAL_RULES = 200
"""At most this many `personal_rules` records per user: the general one and one per workgroup (ADR-478 section 3)."""
MAX_RECORDS = {
    GITHUB: MAX_GITHUB_RECORDS,
    SUBSCRIPTION: MAX_SUBSCRIPTIONS,
    MAILBOX: MAX_MAILBOXES,
    PERSONAL_RULES: MAX_PERSONAL_RULES,
}
_LEGACY = "owner_kind = 'user' AND is_primary"
"""The records the endpoints from before address: user-owned primary ones (every record of a single kind is)."""
ORG_PRIMARY_KINDS = frozenset({PROGRAM_SUBSCRIPTION})
"""The kinds an organization holds one primary record of (ADR-1882 as amended on 2026-12-21: the second agent program's
subscription login held by the organization like its Claude subscriptions, ADR-1892), sealed under the organization's
credential key: the device routes address it with the organization as owner (`put_record`, `get_record`,
`stored_epoch` with `owner_kind` `org`); every other kind of an organization stays behind the routes of its own area.
Its further records of these kinds (amendment of 2026-12-24) are addressed by their ID like its first-program
subscriptions (`agent_hub.subscriptions.routes`)."""
SUBSCRIPTION_KINDS = frozenset({SUBSCRIPTION}) | ORG_PRIMARY_KINDS
"""The kinds the routes by record ID of `agent_hub.subscriptions.routes` serve (`load_subscription`), one per agent
program, each with its own limit of `MAX_SUBSCRIPTIONS`."""
PROGRAM_FULL = {SUBSCRIPTION: "first_program_full", PROGRAM_SUBSCRIPTION: "second_program_full"}
"""The reason of `program_full` per kind of `SUBSCRIPTION_KINDS`."""
ORG_SINGLE_KINDS = ORG_PRIMARY_KINDS | {KAS}
"""Every kind an organization holds one primary record of: those of `ORG_PRIMARY_KINDS` and, since the owner decision
of 2026-12-23 (ADR-418 and ADR-1892 as amended), its KAS login (`kas`), which only the routes of
`agent_hub.credentials.orgkas` address and no device reads. Each is listed for the rotation of the organization's key
(`program_records` of `agent_hub.subscriptions.routes.get_org_subscriptions`) and sealed again by it."""
_PRIMARY = "owner_kind = %s AND is_primary"
"""`_LEGACY` for either kind of owner: the owner's primary record (an organization's only of `ORG_PRIMARY_KINDS`)."""
_LOCK_ORG = "SELECT 1 FROM hub.org WHERE id = %s FOR NO KEY UPDATE"
_LOCK_PRINCIPAL = "SELECT 1 FROM hub.principal WHERE id = %s FOR UPDATE"
"""The row locks of `lock_owner`."""


def primary_kind(owner_kind: str, kind: str) -> bool:
    """An owner of `owner_kind` may hold a primary record of `kind` the device routes address: a user every kind, an
    organization only the kinds of `ORG_PRIMARY_KINDS`."""
    return owner_kind == USER or kind in ORG_PRIMARY_KINDS


MAX_CT_CHARS = 87382
"""The `ct` limit of `contracts/common.json` `credential_record` (64 KiB)."""


@dataclass(frozen=True)
class Author:
    """Who writes a record: a user (the owner), the owner's own-identity agent (`kind` `agent`, `user` the owner) or a
    device, with the Ed25519 public key of its signatures."""

    id: UUID
    kind: str
    sig_public: bytes
    user: UUID | None = None

    @property
    def device_id(self) -> UUID | None:
        return self.id if self.kind == "device" else None

    @property
    def actor(self) -> tuple[str, UUID]:
        """The audit actor `(kind, id)`: an agent's user (the agent ID is in `audit.agent_id`)."""
        if self.kind == "agent" and self.user is not None:
            return "user", self.user
        return self.kind, self.id


@dataclass(frozen=True)
class Owner:
    """The owner of a record: a user or an organization (`owner_kind`)."""

    id: UUID
    kind: str


@dataclass(frozen=True)
class Stored:
    """A stored record."""

    id: UUID
    version: int
    header_text: str
    ct: bytes
    sig: bytes


@dataclass(frozen=True)
class Change:
    """The outcome of a write: the version now stored, the devices that got a change notice and the recipients of
    the wraps stored with it (a company record's new key epoch); `stored` false for an idempotent repeat of the bytes
    stored already, which writes no version (`put_record`, `put_identity`); `record` the ID of the record a deletion
    removed (`delete_record`), None otherwise."""

    version: int
    devices: tuple[UUID, ...]
    recipients: frozenset[str] = frozenset()
    stored: bool = True
    record: UUID | None = None


@dataclass(frozen=True)
class OrgKey:
    """The new epoch of an organization's credential key that a company record write creates, with its wraps."""

    epoch: int
    wraps: Sequence[Mapping[str, Any]]


@dataclass(frozen=True)
class GithubApp:
    """The public part of a company `github` record that holds a GitHub App (ADR-681 section 1): App ID and slug."""

    app_id: int
    slug: str

    def json(self) -> dict[str, Any]:
        """The `app` object of `github_identity_meta`."""
        return {"app_id": self.app_id, "slug": self.slug}


@dataclass(frozen=True)
class Rotation:
    """The outcome of a rotation: the devices with a notice and the recipients of the stored wraps."""

    devices: tuple[UUID, ...]
    recipients: frozenset[str]


def _crypto_refusal(error: CryptoError) -> HubError:
    return HubError(error.code if error.code in ERROR_STATUSES else "request_invalid")


def record_json(header_text: str, ct: bytes, sig: bytes) -> dict[str, Any]:
    """The API form of a stored record."""
    return {"header": json.loads(header_text), "ct": b64u_encode(ct), "sig": b64u_encode(sig)}


def identity_key(connection: Connection, user_id: UUID) -> bytes | None:
    """The identity signing key of a registered user."""
    row = connection.execute("SELECT sig_pub FROM hub.user_identity WHERE user_id = %s", (user_id,)).fetchone()
    return None if row is None else bytes(row[0])


def device_key(connection: Connection, device_id: UUID) -> bytes:
    """The signing key of a device (the gate admitted it, so it exists)."""
    row = connection.execute("SELECT sig_pub FROM hub.device WHERE id = %s", (device_id,)).fetchone()
    return bytes(cast(tuple[bytes], row)[0])


@dataclass(frozen=True)
class Verified:
    """A record that passed `verified_record`: its checked header and the parts the hub stores - the canonical header,
    the raw ciphertext and the raw signature -, each made once, so a write of many records in one request
    (`agent_hub.subscriptions.orgowned.rotate_org`, ADR-1191) decodes nothing twice."""

    header: dict[str, object]
    header_text: str
    ct: bytes
    sig: bytes


_RECORD_KEYS = frozenset({"header", "ct", "sig"})


def _checked(record: object, key: bytes) -> Verified:
    """The checks of `agent_hub.crypto.signed.verify` on a record, in its order and with its codes, keeping the parts
    they make: `verify` gives back neither the canonical header nor the raw signature, so the hub made both a second
    time for every record it stores. Kept here, not in the reference crypto, which `agent_runner.crypto` copies
    unchanged (as `agent_hub.subscriptions.verdict.verify_stored`); `test_access_signatures.py` holds both to the same
    answers."""
    data = require_keys(record, _RECORD_KEYS)
    header = credential_format.check_header(data["header"])
    ct = b64u_decode(data["ct"])
    if len(ct) > credential_format.MAX_CT_BYTES:
        fail("size_exceeded")
    header_text, sig = canonical(header), data["sig"]
    if not isinstance(sig, str) or not is_b64u(sig):
        fail("signature_invalid")
    raw = b64u_decode(sig)
    ed25519_verify(key, raw, P + credential_format.FORMAT.sig_label + header_text + ct)
    return Verified(header=header, header_text=header_text.decode("ascii"), ct=ct, sig=raw)


def verified_record(record: object, *, owner: UUID, kind: str, author: Author, epoch: int | None) -> Verified:
    """Steps 1 and 2 of the module docstring plus the epoch (`epoch_stale`), and the parts to store."""
    if isinstance(record, Mapping) and isinstance(record.get("ct"), str) and len(record["ct"]) > MAX_CT_CHARS:
        raise HubError("size_exceeded")
    try:
        found = _checked(record, author.sig_public)
    except CryptoError as error:
        raise _crypto_refusal(error) from None
    header = found.header
    if header["owner"] != str(owner) or header["kind"] != kind or header["author"] != str(author.id):
        raise HubError("header_invalid")
    if header["epoch"] != epoch:
        raise HubError("epoch_stale")
    from agent_hub.subscriptions import verdict  # noqa: PLC0415 - verdict imports this module

    if kind in verdict.KINDS:
        # the check just made of the bytes every writer of a subscription record stores, kept for the verdicts that read
        # them later (`verdict.keep`, ADR-1191)
        verdict.keep(found.header_text, found.ct, found.sig, author.sig_public, header["epoch"])
    return found


def verify_record(record: object, *, owner: UUID, kind: str, author: Author, epoch: int | None) -> dict[str, object]:
    """The checked header of `verified_record`."""
    return verified_record(record, owner=owner, kind=kind, author=author, epoch=epoch).header


def lock_owner(connection: Connection, owner: UUID, owner_kind: str = USER) -> None:
    """Serialise the credential writes of one owner (row lock on the user's principal or on the organization).

    The organization's row is locked `FOR NO KEY UPDATE`: every stored event holds it `FOR KEY SHARE` until its commit,
    also while it waits for the audit lock (`agent_hub.orgs.logs.org_row_shared`), and those holders overlap without a
    gap on a busy hub, so a lock they exclude was never free and the writer waited for minutes. An append to the
    organization's log (`FOR UPDATE`), a reader that decides by the log (`FOR SHARE`) and another credential write
    still exclude this one."""
    connection.execute(_LOCK_ORG if owner_kind == ORG else _LOCK_PRINCIPAL, (owner,))


def _stored(
    connection: Connection, owner: UUID, kind: str, *, lock: bool = False, owner_kind: str = USER
) -> Stored | None:
    suffix = " FOR UPDATE" if lock else ""
    row = connection.execute(
        "SELECT id, version, header_text, ct, sig FROM hub.credential WHERE owner_id = %s AND kind = %s"
        f" AND {_PRIMARY}{suffix}",
        (owner, kind, owner_kind),
    ).fetchone()
    return None if row is None else Stored(row[0], row[1], row[2], bytes(row[3]), bytes(row[4]))


def _has_primary(connection: Connection, owner: UUID, kind: str) -> bool:
    row = connection.execute(
        "SELECT 1 FROM hub.credential WHERE owner_id = %s AND kind = %s AND is_primary", (owner, kind)
    ).fetchone()
    return row is not None


def _new_primary(connection: Connection, owner: Owner, kind: str) -> bool:
    """A new record of `put_identity` is primary: a user's first `github` or `mailbox` record (the mailbox of the
    automatic login, ADR-099 section 2), never a subscription."""
    return kind in (GITHUB, MAILBOX) and owner.kind == USER and not _has_primary(connection, owner.id, kind)


def _is_primary(connection: Connection, record_id: UUID) -> bool:
    row = connection.execute("SELECT is_primary FROM hub.credential WHERE id = %s", (record_id,)).fetchone()
    return bool(row is not None and row[0])


def held_subscriptions(connection: Connection, owner: UUID, kind: str) -> int:
    """The subscriptions of one program (`kind`) the owner holds that count against its `MAX_SUBSCRIPTIONS`: every
    record of the kind, the primary one included (the index of the owner's records by kind)."""
    row = connection.execute(
        "SELECT count(*) FROM hub.credential WHERE owner_id = %s AND kind = %s", (owner, kind)
    ).fetchone()
    return int(cast(tuple[int], row)[0])


_REMOVED = (
    "SELECT EXISTS (SELECT 1 FROM hub.audit WHERE org_id = %s AND target_id = %s AND action = 'credential.delete')"
)
"""Whether a record of an ID was removed from an organization (`removed`), also before the history of the removed rows
began (2026-12-10): one probe of `audit_org_target_action_newest`."""
_REMOVED_ROW = (
    "SELECT EXISTS (SELECT 1 FROM hub.row_history WHERE table_name = 'credential' AND op = 'delete'"
    " AND row_key ->> 'id' = %s)"
)
"""Whether a record of an ID was removed, whoever owned it: the history row its deletion leaves (rule E-66), one probe
of the partial index over the removed credential records."""


def removed(connection: Connection, owner: Owner, record_id: UUID) -> bool:
    """A record with this ID, which no longer exists, was removed before: a login that names such an ID creates no
    record (ADR-1882, "Built: the records are managed by ID" point 4). The trace the hard deletion leaves is written in
    its transaction and never deleted: its history row, whoever owned the record then - an organization's record may
    have moved back to a person who removed it while the login was open -, and for an organization also the audit of its
    own deletion (`delete_identity`). The caller holds the owner's lock."""
    row = connection.execute(_REMOVED_ROW, (str(record_id),)).fetchone()
    if not cast(tuple[bool], row)[0] and owner.kind == ORG:
        row = connection.execute(_REMOVED, (owner.id, str(record_id))).fetchone()
    return bool(cast(tuple[bool], row)[0])


WRITTEN_BEFORE = (
    "SELECT 1 FROM hub.audit WHERE actor_id = %s AND target_id = %s AND org_id IS NULL AND action = 'credential.put'"
    " ORDER BY (- seq) LIMIT 1"
)
"""The newest version a user ever wrote under a record ID (`written_before`): one probe of the partial index
`audit_account_credential`, the only one that returns the order `(- seq)` for account rows."""


def written_before(connection: Connection, user: UUID, record_id: UUID) -> bool:
    """The user, or an agent of the user, stored a version of an own credential record with this ID, which may be
    deleted since: the audit of the write, in the transaction of the write and never deleted. The caller holds the
    owner's lock (`lock_owner`), so no write or deletion of the owner runs beside the answer."""
    return connection.execute(WRITTEN_BEFORE, (user, str(record_id))).fetchone() is not None


def program_full(kind: str) -> HubError:
    """The refusal of one more subscription of the program `kind` beyond its `MAX_SUBSCRIPTIONS`: `size_exceeded` whose
    reason names the program (`PROGRAM_FULL`), since the other program's limit may have places left."""
    return HubError("size_exceeded", detail={"reason": PROGRAM_FULL[kind]})


def _insert(
    connection: Connection,
    *,
    owner: Owner,
    kind: str,
    header: Mapping[str, Any],
    content: tuple[str, bytes, bytes],
    now: datetime,
    primary: bool,
    address: tuple[int | None, str | None] = (None, None),
) -> UUID:
    """Store a new record (`size_exceeded` beyond `MAX_RECORDS` and, for a subscription, beyond the
    `MAX_SUBSCRIPTIONS` of its program, `program_full`; `409 id_conflict` for a used ID, and for a record of
    `ORCHESTRATOR_KINDS` also for one of a deleted record, `written_before`). `address`: the epoch and the sealed
    address of a subscription (`given.Given.checked`), without which the database refuses one (ADR-1892 section 6e)."""
    if kind in SUBSCRIPTION_KINDS:
        if held_subscriptions(connection, owner.id, kind) >= MAX_SUBSCRIPTIONS:
            raise program_full(kind)
    elif kind in MAX_RECORDS:
        count = connection.execute(
            "SELECT count(*) FROM hub.credential WHERE owner_id = %s AND kind = %s", (owner.id, kind)
        ).fetchone()
        if cast(tuple[int], count)[0] >= MAX_RECORDS[kind]:
            raise HubError("size_exceeded")
    record_id = UUID(cast(str, header["id"]))
    if kind in ORCHESTRATOR_KINDS and written_before(connection, owner.id, record_id):
        raise HubError("id_conflict")
    try:
        with connection.transaction():
            connection.execute(
                "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                " owner_kind, created_at, is_primary, address_epoch, address)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    record_id,
                    owner.id,
                    kind,
                    header["version"],
                    header["epoch"],
                    *content,
                    now,
                    owner.kind,
                    now,
                    primary,
                    *address,
                ),
            )
    except psycopg.errors.UniqueViolation:
        raise HubError("id_conflict") from None
    return record_id


def _created_under(connection: Connection, kind: str, record_id: UUID, now: datetime) -> None:
    """A new subscription record ends every address stored under its ID (ADR-1892 section 6c): a caller names the ID of
    a new record, so a record created under the ID of a deleted one never shows that record's address
    (`agent_hub.subscriptions.addresses.clear`, one statement, in the transaction of the insert)."""
    from agent_hub.subscriptions import addresses  # noqa: PLC0415 - the subscriptions area imports this module

    if kind in ADDRESSED:
        addresses.clear(connection, record_id, now)


def _first_of(connection: Connection, owner: UUID, kind: str) -> None:
    """A new primary subscription starts without the reading and the refusal of the one before it
    (`agent_hub.subscriptions.outcomes.forget`)."""
    from agent_hub.subscriptions import outcomes  # noqa: PLC0415 - the subscriptions area imports this module

    outcomes.forget(connection, owner=owner, kind=kind)


Said = Literal["login", "kept", "ended"]
"""What a write of a stored record says of its login: the version holds a new one, the stored one (new words, a new key,
a renewal without a new login), or none any more, because its owner logged out."""
LOGGED_IN = "c.ended_version IS DISTINCT FROM c.version"
"""SQL over a credential `c`: its owner did not log out of it. The hub cannot open a record, so it keeps the version
that ended the login (`ended_version`, hub migration `20261229090909_credential_ended_version`); every later version
that keeps the login carries it (`SAME_LOGIN`), and a login ends it, also one a hub from before the column stores,
which raises the version alone."""
LOGIN_AT = "CASE WHEN c.login_kept_version = c.version THEN c.login_at ELSE c.updated_at END"
"""SQL over a credential `c`: when the login it holds was written. That is the record's last write, unless that one kept
the login (`SAME_LOGIN`): then the time it carried along (`login_at`, which counts while `login_kept_version` is the
version, hub migration `20270101102500_credential_login_at`). A write of a hub from before the columns raises the
version alone and counts as a login, as it did there."""
SAME_LOGIN = (
    "ended_version = CASE WHEN {c}.ended_version = {c}.version THEN {version} END,"
    " login_at = CASE WHEN {c}.login_kept_version = {c}.version THEN {c}.login_at ELSE {c}.updated_at END,"
    " login_kept_version = {version}"
)
"""The assignments of a write that keeps the login: a record without one stays without one under the new `version`, and
the time of the login stays (`LOGIN_AT`); `c` names the table's row before the write. `version` stands there twice."""
_ENDED = {
    "login": "ended_version = NULL, login_ends_at = NULL",
    "kept": SAME_LOGIN.format(c="credential", version="%(version)s"),
    "ended": "ended_version = %(version)s, login_ends_at = NULL",
}


def with_login(connection: Connection, found: Iterable[UUID]) -> set[UUID]:
    """Those of the records `found` that hold a login (`LOGGED_IN`), in one statement, none without a record."""
    asked = list(set(found))
    if not asked:
        return set()
    rows = connection.execute(
        f"SELECT c.id FROM hub.credential c WHERE c.id = ANY(%s::uuid[]) AND {LOGGED_IN}", (asked,)
    )
    return {row[0] for row in rows.fetchall()}


def _update(
    connection: Connection,
    record_id: UUID,
    header: Mapping[str, Any],
    content: tuple[str, bytes, bytes],
    now: datetime,
    *,
    address: tuple[int | None, str | None] = (None, None),
    said: Said = "login",
) -> None:
    """Replace the stored version; a subscription keeps its stored address unless the write brings one (`address`), and
    `said` decides whether the record holds a login (`LOGGED_IN`)."""
    header_text, ct, sig = content
    connection.execute(
        "UPDATE hub.credential SET version = %(version)s, epoch = %(epoch)s, header_text = %(header)s, ct = %(ct)s,"
        " sig = %(sig)s, updated_at = %(now)s, address_epoch = coalesce(%(address_epoch)s, address_epoch),"
        f" address = coalesce(%(address)s, address), {_ENDED[said]} WHERE id = %(id)s",
        {
            "version": header["version"],
            "epoch": header["epoch"],
            "header": header_text,
            "ct": ct,
            "sig": sig,
            "now": now,
            "address_epoch": address[0],
            "address": address[1],
            "id": record_id,
        },
    )


def _audit(
    connection: Connection,
    action: str,
    actor: Author | None,
    now: datetime,
    *,
    target_kind: str,
    target_id: str,
    detail: Mapping[str, Any],
    org_id: UUID | None = None,
) -> None:
    actor_kind, actor_id = ("hub", None) if actor is None else actor.actor
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind=actor_kind,
            actor_id=actor_id,
            action=action,
            result="ok",
            org_id=org_id,
            device_id=None if actor is None else actor.device_id,
            target_kind=target_kind,
            target_id=target_id,
            detail=dict(detail),
        ),
    )


def _checked_content(
    record: Mapping[str, Any], header: Mapping[str, object], expected_version: int
) -> tuple[str, bytes, bytes]:
    """Step 2: `version` is `expected_version + 1`; the stored form `(header_text, ct, sig)`."""
    if header["version"] != expected_version + 1:
        raise HubError("request_invalid", detail={"pointers": ["/record/header/version"]})
    return canonical(dict(header)).decode("ascii"), b64u_decode(record["ct"]), b64u_decode(record["sig"])


def _put_audit(
    connection: Connection,
    author: Author,
    owner: Owner,
    *,
    record_id: UUID,
    version: int,
    now: datetime,
    kind: str,
    wg: UUID | None = None,
    app: GithubApp | None = None,
) -> None:
    _audit(
        connection,
        "credential.put",
        author,
        now,
        target_kind="credential",
        target_id=str(record_id),
        detail={"kind": kind, "version": version, "owner_kind": owner.kind, **_wg_detail(wg), **_app_detail(app)},
        org_id=owner.id if owner.kind == ORG else None,
    )


def _app_detail(app: GithubApp | None) -> dict[str, Any]:
    """`app_id` and `app_slug` of the audit detail of a company record that holds a GitHub App (ADR-681), else
    nothing."""
    return {} if app is None else {"app_id": app.app_id, "app_slug": app.slug}


def github_app(connection: Connection, record_id: UUID) -> GithubApp | None:
    """The App of a company `github` record (`hub.github_app`), None for a record without one."""
    row = connection.execute("SELECT app_id, slug FROM hub.github_app WHERE identity_id = %s", (record_id,)).fetchone()
    return None if row is None else GithubApp(int(row[0]), row[1])


def github_apps(connection: Connection, record_ids: Sequence[UUID]) -> dict[UUID, GithubApp]:
    """The Apps of the records among `record_ids` that hold one."""
    rows = connection.execute(
        "SELECT identity_id, app_id, slug FROM hub.github_app WHERE identity_id = ANY(%s::uuid[])", (list(record_ids),)
    ).fetchall()
    return {row[0]: GithubApp(int(row[1]), row[2]) for row in rows}


def _store_app(
    connection: Connection, record_id: UUID, app: GithubApp | None, *, author: Author, now: datetime
) -> None:
    """Write or remove the App row of a `github` record with its version (ADR-681 section 1). The organization's chosen
    installation (`installation_id`, `account_id`, ADR-1759 section 1), its further installations
    (`further_installations`, ADR-2842) and its head read installation (`head_read_installation_id`,
    `head_read_account_id`, ADR-1778 section 9) belong to the App of the row: a version
    that names another App clears them, one without an App removes them with the row."""
    if app is None:
        connection.execute("DELETE FROM hub.github_app WHERE identity_id = %s", (record_id,))
        return
    connection.execute(
        "INSERT INTO hub.github_app (identity_id, app_id, slug, set_by, set_at) VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT (identity_id) DO UPDATE SET app_id = EXCLUDED.app_id, slug = EXCLUDED.slug,"
        " set_by = EXCLUDED.set_by, set_at = EXCLUDED.set_at,"
        " installation_id = CASE WHEN hub.github_app.app_id = EXCLUDED.app_id THEN hub.github_app.installation_id END,"
        " account_id = CASE WHEN hub.github_app.app_id = EXCLUDED.app_id THEN hub.github_app.account_id END,"
        " further_installations = CASE WHEN hub.github_app.app_id = EXCLUDED.app_id"
        " THEN hub.github_app.further_installations ELSE '[]' END,"
        " head_read_installation_id = CASE WHEN hub.github_app.app_id = EXCLUDED.app_id"
        " THEN hub.github_app.head_read_installation_id END,"
        " head_read_account_id = CASE WHEN hub.github_app.app_id = EXCLUDED.app_id"
        " THEN hub.github_app.head_read_account_id END",
        (record_id, app.app_id, app.slug, author.actor[1], now),
    )


def _wg_detail(wg: UUID | None) -> dict[str, str]:
    """`wg_id` of the audit detail of a workgroup's `personal_rules` record (ADR-478 section 3), else nothing."""
    return {} if wg is None else {"wg_id": str(wg)}


@dataclass(frozen=True)
class Compared:
    """Another record of the owner in the one state the caller compared the written one with: its ID, its version and
    its signature."""

    id: UUID
    version: int
    sig: bytes


def another(expected_sig: bytes | None, stored: bytes | None) -> bool:
    """The caller opened another record than the stored one (its signature, None without a record): also the same
    version of one deleted and created again, and one that is gone."""
    return expected_sig is not None and stored != expected_sig


def check_record_id(header: Mapping[str, object], stored: UUID) -> None:
    """`400 request_invalid` (pointer `/record/header/id`) for a write addressed by its kind whose record is not the
    stored one. Compared before the version and the signature: `version_conflict` tells a client to read again and
    write once more, which would put a write made for one record over another one that took its place."""
    if header["id"] != str(stored):
        raise HubError("request_invalid", detail={"pointers": ["/record/header/id"]})


def _check_compared(connection: Connection, owner: Owner, compared: Compared | None) -> None:
    """`409 version_conflict` (`detail.compared`: its ID) when the record `compared` is no longer the owner's in that
    state. The caller holds the owner's lock, which every write of the owner's records takes."""
    if compared is None:
        return
    row = connection.execute(
        "SELECT version, sig FROM hub.credential WHERE id = %s AND owner_id = %s AND owner_kind = %s",
        (compared.id, owner.id, owner.kind),
    ).fetchone()
    if row is None or (row[0], bytes(row[1])) != (compared.version, compared.sig):
        raise HubError("version_conflict", detail={"compared": str(compared.id)})


def put_record(
    connection: Connection,
    *,
    owner: UUID,
    kind: str,
    record: Mapping[str, Any],
    expected_version: int,
    author: Author,
    now: datetime,
    root_key: bytes,
    bot_id: int | None = None,
    owner_kind: str = USER,
    given: Given = NONE,
    expected_sig: bytes | None = None,
    said: Said = "login",
) -> Change:
    """Store a new version of the user's primary record of `kind` (module docstring); `bot_id` the plaintext bot ID of
    a `telegram_bot` record (required for it, refused for every other kind), mirrored in the same transaction. With
    `owner_kind` `org` the organization's primary record of a kind of `ORG_PRIMARY_KINDS`, sealed under the current
    epoch of its credential key (`403 forbidden` for any other kind); the caller checked the writer (`writes_for`).
    `given`: the sealed addresses a subscription comes with (`agent_hub.credentials.given`). `expected_sig` and `said`
    as in `put_identity`."""
    if (bot_id is not None) != (kind == TELEGRAM_BOT):
        raise HubError("request_invalid", detail={"pointers": ["/bot_id"]})
    if not primary_kind(owner_kind, kind):
        raise HubError("forbidden")
    lock_owner(connection, owner, owner_kind)
    header = verify_record(record, owner=owner, kind=kind, author=author, epoch=cred_epoch(connection, str(owner)))
    content = _checked_content(record, header, expected_version)
    stored = _stored(connection, owner, kind, lock=True, owner_kind=owner_kind)
    if stored is not None and (stored.header_text, stored.ct, stored.sig) == content:
        if bot_id is not None and telegram.stored_bot(connection, stored.id) != bot_id:
            raise HubError("request_invalid", detail={"pointers": ["/bot_id"]})
        unchanged()
        return Change(version=stored.version, devices=(), stored=False)
    if stored is not None:
        check_record_id(header, stored.id)
    current = 0 if stored is None else stored.version
    if expected_version != current or another(expected_sig, None if stored is None else stored.sig):
        raise HubError("version_conflict", detail={"expected": current})
    user = Owner(owner, owner_kind)
    address = given.checked(kind, header["epoch"], new=stored is None)
    if stored is None:
        record_id = _insert(
            connection, owner=user, kind=kind, header=header, content=content, now=now, primary=True, address=address
        )
        _created_under(connection, kind, record_id, now)
        _first_of(connection, owner, kind)
    else:
        record_id = stored.id
        _update(connection, record_id, header, content, now, address=address, said=said)
    if bot_id is not None and telegram.mirror(connection, record_id, owner, bot_id, now):
        detail = telegram.audit_detail(connection, owner)  # the state went back to `unchecked`
        _audit(connection, "telegram.status", author, now, target_kind="user", target_id=str(owner), detail=detail)
    version = cast(int, header["version"])
    _put_audit(connection, author, user, record_id=record_id, version=version, now=now, kind=kind)
    # an organization's record is noticed to every holder of its key, as its first-program subscriptions (`notices`)
    devices = notices.note_change(connection, owner, [kind], now, root_key=root_key, except_device=author.device_id)
    return Change(version=version, devices=tuple(devices))


def delete_record(connection: Connection, *, owner: Author, kind: str, now: datetime, root_key: bytes) -> Change:
    """Hard-delete the user's primary record of `kind` (`404 not_found` when there is none); the change names the
    deleted record (`record`), whose row the deletion holds until the transaction ends."""
    lock_owner(connection, owner.id)
    row = connection.execute(
        f"DELETE FROM hub.credential WHERE owner_id = %s AND kind = %s AND {_LEGACY} RETURNING id, version",
        (owner.id, kind),
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    if kind == TELEGRAM_BOT:  # its mirror row stays, marked removed and unclaimed (E-66)
        telegram.remove(connection, row[0], now)
    _audit(
        connection,
        "credential.delete",
        owner,
        now,
        target_kind="credential",
        target_id=str(row[0]),
        detail={"kind": kind, "version": row[1], "owner_kind": USER},
    )
    devices = notices.note_change(connection, owner.id, [kind], now, root_key=root_key)
    return Change(version=row[1], devices=tuple(devices), record=UUID(str(row[0])))


@dataclass(frozen=True)
class Identity:
    """A stored record of a kind in `MULTI_KINDS` with the metadata its endpoints show (a GitHub identity or a
    subscription)."""

    id: UUID
    owner: Owner
    primary: bool
    version: int
    epoch: int
    header_text: str
    ct: bytes
    sig: bytes
    created_at: datetime
    updated_at: datetime
    kind: str = GITHUB
    login_ends_at: datetime | None = None
    """When the login of a subscription itself ends, as a device read it in the sealed record (`keep_end`)."""

    def meta(self, app: GithubApp | None = None) -> dict[str, Any]:
        """The `github_identity_meta` object; `app` the record's GitHub App (ADR-681), None for a record without."""
        return {
            "id": str(self.id),
            "owner_id": str(self.owner.id),
            "owner_kind": self.owner.kind,
            "primary": self.primary,
            "version": self.version,
            "epoch": self.epoch,
            "created_at": format_time(self.created_at),
            "updated_at": format_time(self.updated_at),
            "app": None if app is None else app.json(),
        }

    def answer(self) -> dict[str, Any]:
        """The body of `GET /v1/device/github-identities/{id}` (and the start of `GET /v1/github-identities/{id}`)."""
        return {
            "owner_id": str(self.owner.id),
            "owner_kind": self.owner.kind,
            "primary": self.primary,
            "record": record_json(self.header_text, self.ct, self.sig),
        }


IDENTITY_COLUMNS = (
    "id, owner_id, owner_kind, is_primary, version, epoch, header_text, ct, sig, created_at, updated_at, kind,"
    " login_ends_at"
)
KEEP_END = (
    "UPDATE hub.credential SET login_ends_at = %(ends)s WHERE id = %(id)s AND sig = %(sig)s"
    " AND login_ends_at IS DISTINCT FROM %(ends)s"
)


def keep_end(connection: Connection, record_id: UUID, sig: bytes, ends: datetime | None) -> None:
    """Keep when the login of the stored subscription `record_id` ends, as a device read it in the record with the
    signature `sig`; nothing for another version, and no write for what is kept already. A write that brings a new
    login or ends one removes it (`_ENDED`), one that keeps the login keeps it."""
    connection.execute(KEEP_END, {"ends": ends, "id": record_id, "sig": sig})


def identity_of(row: Sequence[Any]) -> Identity:
    """An `Identity` from a row of `IDENTITY_COLUMNS`."""
    return Identity(
        row[0],
        Owner(row[1], row[2]),
        row[3],
        row[4],
        row[5],
        row[6],
        bytes(row[7]),
        bytes(row[8]),
        row[9],
        row[10],
        row[11],
        row[12],
    )


def owner_identities(connection: Connection, owner_id: UUID, kind: str = GITHUB) -> list[dict[str, Any]]:
    """The metadata of every record of `kind` of an owner (user or organization), newest change first (then ID
    descending), each with its GitHub App (ADR-681)."""
    rows = connection.execute(
        f"SELECT {IDENTITY_COLUMNS} FROM hub.credential WHERE owner_id = %s AND kind = %s"
        " ORDER BY updated_at DESC, id DESC",
        (owner_id, kind),
    ).fetchall()
    return metas(connection, [identity_of(row) for row in rows])


def metas(connection: Connection, found: Sequence[Identity]) -> list[dict[str, Any]]:
    """The `github_identity_meta` objects of the identities, in their order, each with its GitHub App (ADR-681)."""
    apps = github_apps(connection, [identity.id for identity in found])
    return [identity.meta(apps.get(identity.id)) for identity in found]


def load_identity(connection: Connection, record_id: UUID, kind: str = GITHUB) -> Identity | None:
    """The record of `kind` with the ID, None if there is none."""
    row = connection.execute(
        f"SELECT {IDENTITY_COLUMNS} FROM hub.credential WHERE id = %s AND kind = %s", (record_id, kind)
    ).fetchone()
    return None if row is None else identity_of(row)


def load_subscription(connection: Connection, record_id: UUID) -> Identity | None:
    """The subscription record of either program with the ID (`SUBSCRIPTION_KINDS`), None if there is none."""
    row = connection.execute(
        f"SELECT {IDENTITY_COLUMNS} FROM hub.credential WHERE id = %s AND kind = ANY(%s::text[])",
        (record_id, sorted(SUBSCRIPTION_KINDS)),
    ).fetchone()
    return None if row is None else identity_of(row)


_KAS_AUTHOR = (
    "SELECT header_text FROM hub.credential WHERE owner_id = %s AND kind = %s AND owner_kind = 'org' AND is_primary"
)
"""The header of the organization's KAS login: one probe of the unique index `credential_owner_primary`."""


def _kas_author_left(connection: Connection, org: UUID, persons: frozenset[str]) -> bool:
    """Whether the organization holds its KAS login and the record's author is none of `persons`, the active admins
    and their agents that read the organization's key (`org_cred_reader_sets`): the author left (module docstring)."""
    row = connection.execute(_KAS_AUTHOR, (org, KAS)).fetchone()
    if row is None:
        return False
    author = json.loads(row[0]).get("author")
    return author not in persons


def _new_org_epoch(
    connection: Connection,
    org: UUID,
    key: OrgKey,
    *,
    author: Author,
    now: datetime,
    root_key: bytes,
    pointer: str = "/key/wraps",
) -> frozenset[str]:
    """Store the next epoch of the org's credential key and its wraps (module docstring); their recipients. The wraps
    must reach every reader device; wraps for active admins and their agents are stored as well (KM-35 as amended by
    ADR-1892), and an admin without one gets it by catch-up. Not the rotation (`orgowned.rotate_org`, which seals every
    record again): while the organization's KAS login has an author that is no reader any more, `409 conflict` with
    reason `org_rotate_first` (module docstring; `_kas_author_left`)."""
    current = cred_epoch(connection, str(org)) or 0
    if key.epoch != current + 1:
        raise HubError("version_conflict", detail={"expected": current + 1})
    for index, wrap in enumerate(key.wraps):
        if (wrap.get("scope"), wrap.get("scope_id"), wrap.get("epoch")) != (CRED, str(org), key.epoch):
            raise HubError("request_invalid", detail={"pointers": [f"{pointer}/{index}"]})
    readers, persons = org_cred_reader_sets(connection, org, root_key)
    if _kas_author_left(connection, org, persons):
        raise HubError("conflict", detail={"reason": "org_rotate_first"})
    if not readers <= {wrap.get("recipient_id") for wrap in key.wraps}:
        raise HubError("request_invalid", detail={"pointers": [pointer]})
    connection.execute(
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, %s, %s)",
        (org, key.epoch, now),
    )
    stored = store_wraps(connection, list(key.wraps), wrapper=str(author.id), now=now, root_key=root_key)
    return stored.recipients


def _check_key(owner: Owner, kind: str, key: OrgKey | None, *, org_subscriptions: bool) -> None:
    """The owner and the key of a `put_identity` (its docstring): an organization's subscription only while the switch
    is on, with or without a new epoch; any other record of an organization with one, a person's without."""
    org_subscription = owner.kind == ORG and kind in SUBSCRIPTION_KINDS
    if org_subscription and not org_subscriptions:
        raise HubError("request_invalid", detail={"pointers": ["/owner"]})
    if (key is not None and owner.kind != ORG) or (key is None and owner.kind == ORG and not org_subscription):
        raise HubError("request_invalid", detail={"pointers": ["/key"]})


def put_identity(
    connection: Connection,
    *,
    owner: Owner,
    record_id: UUID,
    record: Mapping[str, Any],
    expected_version: int,
    author: Author,
    now: datetime,
    root_key: bytes,
    key: OrgKey | None = None,
    kind: str = GITHUB,
    wg: UUID | None = None,
    app: GithubApp | None = None,
    login: bool = True,
    org_subscriptions: bool = False,
    create: bool = True,
    given: Given = NONE,
    expected_sig: bytes | None = None,
    compared: Compared | None = None,
    said: Said = "login",
) -> Change:
    """Store a version of the owner's record `record_id` of `kind` (module docstring): the checks of `put_record`, with
    the record addressed by its ID (a record of another owner or kind under the ID is `409 id_conflict`). A user's
    record is sealed under the user's current `CK` epoch; a company record (owner an organization) comes with `key`,
    the next epoch of the org's credential key, which is stored with its wraps in the same transaction (`key` is
    `request_invalid` for a user's record and required for a company record). `wg`: the workgroup of a
    `personal_rules` record, named in the audit. `app`: the GitHub App a `github` record holds (ADR-681; the caller
    checked who may store it), stored with the version and named in the audit; a version without it removes the App
    of the record. A repeat of the stored bytes with another App is `request_invalid` (pointer `/app`). `login` False
    (a `mailbox` with the provider's own sign-in, ADR-904 stage S2c): a new record never becomes primary - the mailbox
    of the automatic login signs in with a password -, and the primary record is never stored so (`request_invalid`,
    pointer `/login`). An organization's subscription (`org_subscriptions`: the switch of that name on, ADR-1892) is
    sealed under the organization's current epoch like a user's further subscription; `key` is optional for it (the
    first epoch, made by an admin when the organization has none yet); a new epoch's wraps must reach every reader
    device, its wraps for admins and their agents are stored as well, and an admin without one gets it by catch-up
    (`_new_org_epoch`). While the switch is off an organization's subscription is `request_invalid` (pointer
    `/owner`). A subscription of the second program is written by the same rules, a person's and an organization's
    (owner order of 2026-12-27). `create` False: only a stored record is written, a missing one is `403 forbidden` -
    judged under the owner's lock, so no deletion between the caller's check and the write creates a record the caller
    may not create. `given`: the sealed addresses a subscription comes with (`agent_hub.credentials.given`).
    `expected_sig`: the signature of the stored record the caller opened, compared like `expected_version`; without a
    stored record nothing has it, so it is a conflict too. `compared`: another record of the owner that must still be in
    the state the caller compared this one with (`_check_compared`). `said`: what a new version of a stored subscription
    says of its login (`Said`); a new record always holds one."""
    lock_owner(connection, owner.id, owner.kind)
    _check_key(owner, kind, key, org_subscriptions=org_subscriptions)
    epoch = key.epoch if key is not None else cred_epoch(connection, str(owner.id))
    header = verify_record(record, owner=owner.id, kind=kind, author=author, epoch=epoch)
    if header["id"] != str(record_id):
        raise HubError("request_invalid", detail={"pointers": ["/record/header/id"]})
    content = _checked_content(record, header, expected_version)
    row = connection.execute(
        "SELECT owner_id, kind, version, header_text, ct, sig FROM hub.credential WHERE id = %s FOR UPDATE",
        (record_id,),
    ).fetchone()
    if row is not None and (row[0], row[1]) != (owner.id, kind):
        raise HubError("id_conflict")
    if row is not None and (row[3], bytes(row[4]), bytes(row[5])) == content:
        if kind == GITHUB and github_app(connection, record_id) != app:
            raise HubError("request_invalid", detail={"pointers": ["/app"]})
        unchanged()
        return Change(version=row[2], devices=(), stored=False)
    if row is None and not create:
        raise HubError("forbidden")
    current = 0 if row is None else row[2]
    if expected_version != current or another(expected_sig, None if row is None else bytes(row[5])):
        raise HubError("version_conflict", detail={"expected": current})
    _check_compared(connection, owner, compared)
    address = given.checked(kind, header["epoch"], new=row is None)
    recipients: frozenset[str] = frozenset()
    if key is not None:
        recipients = _new_org_epoch(connection, owner.id, key, author=author, now=now, root_key=root_key)
    if row is None:
        primary = login and _new_primary(connection, owner, kind)
        _insert(
            connection,
            owner=owner,
            kind=kind,
            header=header,
            content=content,
            now=now,
            primary=primary,
            address=address,
        )
        _created_under(connection, kind, record_id, now)
    else:
        if not login and _is_primary(connection, record_id):
            raise HubError("request_invalid", detail={"pointers": ["/login"]})
        _update(connection, record_id, header, content, now, address=address, said=said)
    if kind == GITHUB:
        _store_app(connection, record_id, app, author=author, now=now)
    version = cast(int, header["version"])
    _put_audit(connection, author, owner, record_id=record_id, version=version, now=now, kind=kind, wg=wg, app=app)
    devices = notices.note_change(connection, owner.id, [kind], now, root_key=root_key, except_device=author.device_id)
    return Change(version=version, devices=tuple(devices), recipients=recipients)


def delete_identity(
    connection: Connection,
    identity: Identity,
    *,
    actor: Author | None,
    now: datetime,
    root_key: bytes,
    wg: UUID | None = None,
    opened: tuple[int, bytes] | None = None,
    compared: Compared | None = None,
) -> Change:
    """Hard-delete a record of a kind in `MULTI_KINDS`, an organization's or a person's own, the primary one of the
    second program included (PR-3381); what names it goes with it (foreign keys: defaults, readings, mirrors), no other
    record becomes primary. `wg`: the workgroup of a `personal_rules` record, named in the audit. The caller authorized
    the deletion for the owner `identity` names, read before this owner's lock: the record goes only while it still has
    that owner, else `404 not_found` - a transfer that moved it to another owner meanwhile
    (`subscriptions.orgowned.put_item`, which holds the owners' locks) is never undone by a deletion authorized for the
    former one. `opened`, the version and the signature of the record the caller opened, removes exactly that one: a
    newer version, and one created again under the ID, is `409 version_conflict` with the stored version (`expected`);
    `compared` as in `put_identity`.
    Without `actor` the hub removes it itself (`agent_hub.subscriptions.unfinished`)."""
    lock_owner(connection, identity.owner.id, identity.owner.kind)
    if opened is not None:
        stored = connection.execute(
            "SELECT version, sig FROM hub.credential WHERE id = %s AND owner_id = %s AND owner_kind = %s FOR UPDATE",
            (identity.id, identity.owner.id, identity.owner.kind),
        ).fetchone()
        if stored is not None and (stored[0], bytes(stored[1])) != opened:
            raise HubError("version_conflict", detail={"expected": stored[0]})
    _check_compared(connection, identity.owner, compared)
    row = connection.execute(
        "DELETE FROM hub.credential WHERE id = %s AND owner_id = %s AND owner_kind = %s RETURNING version",
        (identity.id, identity.owner.id, identity.owner.kind),
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    _audit(
        connection,
        "credential.delete",
        actor,
        now,
        target_kind="credential",
        target_id=str(identity.id),
        detail={"kind": identity.kind, "version": row[0], "owner_kind": identity.owner.kind, **_wg_detail(wg)},
        org_id=identity.owner.id if identity.owner.kind == ORG else None,
    )
    devices = notices.note_change(connection, identity.owner.id, [identity.kind], now, root_key=root_key)
    return Change(version=row[0], devices=tuple(devices))


def unmark(connection: Connection, identity: Identity, *, now: datetime, root_key: bytes) -> tuple[UUID, ...]:
    """A person's subscription is no primary one any more (its owner chose its use, module docstring); no other record
    gets the mark. The devices that are told, as after every change of a record. The caller holds the owner's lock
    (`lock_owner`)."""
    connection.execute("UPDATE hub.credential SET is_primary = false WHERE id = %s", (identity.id,))
    return tuple(notices.note_change(connection, identity.owner.id, [identity.kind], now, root_key=root_key))


def make_primary(
    connection: Connection, identity: Identity, *, actor: Author, now: datetime, root_key: bytes
) -> Change:
    """Make a user's `github` record the primary one (atomically: the previous primary record loses the mark);
    an unchanged mark is an idempotent repeat."""
    lock_owner(connection, identity.owner.id)
    current = connection.execute(
        "SELECT id FROM hub.credential WHERE owner_id = %s AND kind = 'github' AND is_primary", (identity.owner.id,)
    ).fetchone()
    if current is not None and current[0] == identity.id:
        unchanged()
        return Change(version=identity.version, devices=())
    connection.execute(
        "UPDATE hub.credential SET is_primary = false WHERE owner_id = %s AND kind = 'github' AND is_primary",
        (identity.owner.id,),
    )
    connection.execute("UPDATE hub.credential SET is_primary = true WHERE id = %s", (identity.id,))
    _audit(
        connection,
        "github.primary",
        actor,
        now,
        target_kind="user",
        target_id=str(identity.owner.id),
        detail={"identity_id": str(identity.id)},
    )
    devices = notices.note_change(connection, identity.owner.id, [GITHUB], now, root_key=root_key)
    return Change(version=identity.version, devices=tuple(devices))


def _check_rotation_wraps(wraps: Sequence[Mapping[str, Any]], owner: UUID, epoch: int) -> None:
    for index, wrap in enumerate(wraps):
        if (wrap.get("scope"), wrap.get("scope_id"), wrap.get("epoch")) != (CRED, str(owner), epoch):
            raise HubError("request_invalid", detail={"pointers": [f"/wraps/{index}"]})
    if not any(wrap.get("recipient_id") == str(owner) for wrap in wraps):
        raise HubError("request_invalid", detail={"pointers": ["/wraps"]})


_NAMED_SINCE = (
    "UPDATE hub.subscription_account p SET seen_at = GREATEST(p.seen_at, %s) FROM hub.credential c"
    " WHERE c.id = p.credential_id"
    " AND c.owner_id = %s AND c.is_primary AND p.source = 'upload' AND p.seen_at >= c.updated_at"
)
"""The upload naming of the owner's primary record made since its last version, the only naming
`agent_hub.subscriptions.accounts.same` reads, kept current by a rotation (`rotate`); the namings of the further
records it seals again go on with `accounts.logins_kept`, and those of the ones it leaves out keep their time."""


def rotate(
    connection: Connection,
    *,
    owner: Author,
    epoch: int,
    wraps: Sequence[Mapping[str, Any]],
    records: Sequence[Mapping[str, Any]],
    now: datetime,
    root_key: bytes,
    author: Author | None = None,
    replaced: Mapping[str, bytes] | None = None,
) -> Rotation:
    """Rotate the owner's `CK` and re-encrypt every record atomically (module docstring); `author` signs the records
    and the wraps when it is not the owner (the owner's own-identity agent, ADR-082 section 9.5). `replaced`: the
    signature of each stored record the caller opened, by the record's ID: a record deleted and created again
    meanwhile has the same ID and may have the same version, and is `version_conflict`, as is one stored again under
    another ID. A record it does not name is compared by its version alone (a client from before the field)."""
    from agent_hub.subscriptions import accounts  # noqa: PLC0415 - the subscriptions area imports this module

    writer = author or owner
    lock_owner(connection, owner.id)
    current = cred_epoch(connection, str(owner.id)) or 0
    if epoch != current + 1:
        raise HubError("version_conflict", detail={"expected": current + 1})
    _check_rotation_wraps(wraps, owner.id, epoch)
    opened = replaced or {}
    stored: dict[str, tuple[UUID, int, bytes]] = {}
    optional: dict[str, tuple[UUID, int, bytes]] = {}
    for kind, record_id, version, primary, sig in connection.execute(
        "SELECT kind, id, version, is_primary, sig FROM hub.credential WHERE owner_id = %s FOR UPDATE", (owner.id,)
    ):
        if kind in MULTI_KINDS and not primary:
            optional[str(record_id)] = (record_id, version, bytes(sig))
        else:
            stored[kind] = (record_id, version, bytes(sig))
    updates: list[tuple[Any, ...]] = []
    rotated_kinds: list[str] = []
    for record in records:
        header = record.get("header")
        kind = header.get("kind") if isinstance(header, dict) else None
        if not isinstance(kind, str) or kind not in KINDS:
            raise HubError("header_invalid")
        checked = verify_record(record, owner=owner.id, kind=kind, author=writer, epoch=epoch)
        previous = optional.pop(cast(str, checked["id"]), None) or stored.pop(kind, None)
        rotated_kinds.append(kind)
        if previous is None or checked["version"] != previous[1] + 1:
            raise HubError("version_conflict")
        if checked["id"] != str(previous[0]):
            if checked["id"] in opened:  # it was opened, and stored again under another ID since
                raise HubError("version_conflict")
            raise HubError("request_invalid", detail={"pointers": ["/records"]})
        if another(opened.get(str(previous[0])), previous[2]):
            raise HubError("version_conflict")
        updates.append(
            (
                checked["version"],
                epoch,
                canonical(checked).decode("ascii"),
                b64u_decode(record["ct"]),
                b64u_decode(record["sig"]),
                now,
                previous[0],
            )
        )
    if stored:
        raise HubError("version_conflict")
    connection.execute(
        "INSERT INTO hub.scope_epoch (scope, scope_id, epoch, created_at) VALUES ('cred', %s, %s, %s)",
        (owner.id, epoch, now),
    )
    stored_wraps = store_wraps(connection, list(wraps), wrapper=str(writer.id), now=now, root_key=root_key)
    # a rotation writes the same login under a new key: a naming made since the record's last version still names its
    # account (`agent_hub.subscriptions.accounts.same`)
    connection.execute(_NAMED_SINCE, (now, owner.id))
    named = set(accounts.named_now(connection, owner.id)) & {values[-1] for values in updates}
    kept = SAME_LOGIN.format(c="credential", version="%s")
    for values in updates:
        connection.execute(
            f"UPDATE hub.credential SET {kept}, version = %s, epoch = %s, header_text = %s, ct = %s, sig = %s,"
            " updated_at = %s WHERE id = %s",
            (values[0], values[0], *values),
        )
    claims.carry(connection, [values[-1] for values in updates])  # the same logins under a new key
    _audit(
        connection,
        "credential.rotate",
        writer,
        now,
        target_kind="credential_key",
        target_id=str(owner.id),
        detail={"epoch": epoch, "records": len(updates)},
    )
    accounts.logins_kept(connection, named, now)
    devices = notices.note_change(connection, owner.id, rotated_kinds, now, root_key=root_key)
    return Rotation(devices=tuple(devices), recipients=stored_wraps.recipients)


def list_records(connection: Connection, owner: UUID, *, mission: bool = True) -> list[dict[str, Any]]:
    """The metadata of the user's primary records, newest change first (then kind descending); with `mission` off
    without the mission of the user's orchestrators (`ORCHESTRATOR_KINDS`)."""
    rows = connection.execute(
        f"SELECT kind, version, epoch, updated_at FROM hub.credential WHERE owner_id = %s AND {_LEGACY}"
        " ORDER BY updated_at DESC, kind DESC",
        (owner,),
    ).fetchall()
    return [
        {"kind": kind, "version": version, "epoch": epoch, "updated_at": format_time(updated_at)}
        for kind, version, epoch, updated_at in rows
        if mission or kind not in ORCHESTRATOR_KINDS
    ]


def stored_epoch(connection: Connection, owner: UUID, kind: str, owner_kind: str = USER) -> tuple[int, str] | None:
    """The epoch and the canonical header of the owner's stored primary record of `kind` (a user's, or with
    `owner_kind` `org` an organization's of `ORG_PRIMARY_KINDS`), None without one (the facts a write without a
    request is judged by, `agent_hub.credentials.renewal`)."""
    row = connection.execute(
        f"SELECT epoch, header_text FROM hub.credential WHERE owner_id = %s AND kind = %s AND {_PRIMARY}",
        (owner, kind, owner_kind),
    ).fetchone()
    return None if row is None else (int(row[0]), str(row[1]))


def primary_id(connection: Connection, owner: UUID, kind: str, owner_kind: str = USER) -> UUID | None:
    """The ID of the owner's stored primary record of the kind, None if there is none."""
    stored = _stored(connection, owner, kind, owner_kind=owner_kind)
    return None if stored is None else stored.id


def get_record(connection: Connection, owner: UUID, kind: str, owner_kind: str = USER) -> dict[str, Any] | None:
    """The owner's stored primary record of the kind (a user's, or with `owner_kind` `org` an organization's of
    `ORG_PRIMARY_KINDS`), None if there is none."""
    stored = _stored(connection, owner, kind, owner_kind=owner_kind)
    return None if stored is None else record_json(stored.header_text, stored.ct, stored.sig)
