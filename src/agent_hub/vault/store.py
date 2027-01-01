"""Items of the agent vault at the hub (ADR-101 decisions 1, 4 and 6; ADR-904 decisions 2 and 13; 02-data-model.md
section 2.7, 03-api.md section 4.8).

The hub stores an item `{header, ct, sig}` as it was sent (04-crypto.md section 4.4a) and sees only what it needs for
routing (ADR-003): the collection, kind, version, key epoch, expiry, policy and revocation. Name, purpose, tags and
the item's fields stay sealed.

**Collections.** `cred` (a personal collection, `scope_id` the owner; ADR-904 decision 2): only the owner reads and
writes it, another user gets `404 not_found` (its existence does not leak). `wg`: readers of the workgroup read,
writers write (`wg:read` / `wg:write`). `org`: members read, admins write (`org:member` / `org:admin`). These are the
holders of the collection's key; the policy limits sessions and tools, not key holders (ADR-904 section 3).

**Writes** (`put_item`) check, in this order: the record form and the author's signature (the caller's identity or
the caller's own-identity agent, `credentials.routes.user_author`); the record's ID; the collection named by the header
and the caller's right on it; the header's author; under a lock of the collection, the collection's current key epoch
(`epoch_stale`), `version` = `expected_version + 1`, an item of the ID in another collection or of another kind
(`409 id_conflict`), a revoked item (`409 conflict`, reason `revoked`), a repeat of the stored bytes and expiry (an
idempotent retry), `expected_version` against the stored version (`409 version_conflict`). A collection holds any
number of items (no fixed count of things people create, KONZEPT A5). A new item gets the default policy: a
workgroup's item is usable in its workgroup, every other item nowhere until its policy names workgroups.

**Policy** (`set_policy`, ADR-101 decision 4): `wgs` the workgroups whose tasks may use the item, `tasks` the tasks
(None: every task of those workgroups) and `tools` the tools (None: every tool of `TOOLS`). A personal item is released
only to workgroups of the owner's private organization in which the owner is the only member with write access now
and that has no active write release to support (ADR-096) (`403 forbidden`; `owner_only`, ADR-904 decision 13, E-72
point 1B): never to a workgroup of a team organization; a workgroup's item only to its workgroup and an
organization's item only to the organization's workgroups (`request_invalid`); a named task must belong to a named
workgroup (`request_invalid`).

**Revocation** (`revoke`): a mark, never a delete (E-66); from then on no device gets the record and no write is taken.

**Release into the VMs** (`set_vm`, ADR-904 decision 3, stage S1c): an item reaches a work or test VM (`VM_TOOLS`) only
while the owner of the task released it for exactly that task, at most `MAX_VM_MINUTES` (8 hours) from the release.
Only a writer of the item's collection who owns the task releases it, and only for a task of a workgroup where the
caller is the only member with write access and no write release to support exists (`vm_writer`: a writer could have
the session print the value) - also in a team organization for a workgroup's or organization's item (`sole_writer`),
only in the owner's private organization for a personal item (`owner_only`, decision 13) - `403 forbidden` otherwise;
an unknown task is `404 not_found`. One release per item: a new one replaces the old one, `task_id` null ends it. No
confirmation step (E-11). Audited as `vault.vm` (the task, the minutes or the end), never content.

**SSH forwarding** (ADR-904 decision 9, stage S1d): the tool `ssh` forwards an `ssh_key` item into a work VM job as an
SSH agent connection (`SSH_KINDS`, reason `kind`), under the same release (reason `vm`). The owner may switch on a
confirmation per session with the release (`confirm`, never a default, E-11); then the tool serves only a session the
owner confirmed (`confirm_session`, reason `confirm`), audited as `vault.confirm`.

**Use** (`use`, ADR-101 decision 2): a device asks for an item for one session and one tool (`device:session`). Which
device may ask follows rule E-62 (ADR-538 sections 1 and 4, ADR-904 section 3): for a session on a platform device
only a valid central executor (named in a valid central certificate, `central.store.is_executor`) assigned to the
session's workgroup - never the runner device the session runs on (`403 forbidden`); for a session on a device of an
organization (the recorded exception of ADR-538 section 6, D-538-1) only that device, checked by
`contexts.store.own_session` at any depth (a session of another device or in a workgroup the device is not assigned to
`403 forbidden`). One other device may ask for a session on a device of an organization: the target of a placed
`test.run` of it (ADR-1776 section 5), with the tools of a test run (`RUN_TOOLS`), only while its attempt runs and only
for the items the run's ticket named (`runplace.store.opens_item`): an active own device of the same organization
assigned to the workgroup; everything after that is decided as for the session's device. An unknown session is
`404 not_found`, and the session must not have ended (`404 not_found`, `session`). The item is asked for the session's
task. The device gets the sealed record only when it holds the collection's key (personal:
`credentials.eligibility.holds`; workgroup: assigned to it; organization: a device of it) - otherwise, like an
unknown item, `404 not_found` - and `refusal` finds nothing: `revoked`, `expired`, `workgroup`, `task`, `tool`,
`owner` (a personal item serves only its owner's tasks, and only while the task's workgroup is one of the owner's
private organization - private, created by the owner, no other user a member - in which the owner is the only
member with write access and that has no active write release to support - checked again at each use, ADR-904
decision 13) or `vm` (a tool of `VM_TOOLS` without a release of the item for the task that has not ended, set by
the task's owner, while the task's workgroup still has no other writer, `vm_writer`) or `kind` (a tool of `VM_TOOLS`
for a kind outside `tool_kinds`) or `confirm` (the tool `ssh` for a session the owner has not confirmed while the
release asks for it).
Every use is audited as `vault.use` with the tool and, for a refusal, its reason - never content.

**Telegram** (ADR-904 stage S2b, `agent_hub.vault.telegram`): the tool `telegram` takes only the kind
`telegram_account` (`kind`) and names its operation, a `telegram.find` or `telegram.send` of the session executed by the
asking device (`404 not_found` otherwise); for a send the hub adds its rate bound (`rate`) and the owner's optional
confirmation per message (`send_confirm_by`; `declined`, `unconfirmed`, or a hold), audited in the same `vault.use`
row with the operation (a held send once).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.agents import hosted
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.central import store as central
from agent_hub.contexts.store import own_session
from agent_hub.credentials.eligibility import holds
from agent_hub.credentials.records import Author, record_json
from agent_hub.crypto import vault as vault_format
from agent_hub.crypto.encoding import b64u_decode, canonical, format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.device.access import DeviceView
from agent_hub.errors import HubError
from agent_hub.events import paging, totals
from agent_hub.orgs import rights
from agent_hub.runplace import store as runplace
from agent_hub.sessions.derive import FINAL
from agent_hub.sessions.effects import Effects
from agent_hub.vault import hold, telegram
from agent_hub.wraps.rules import cred_epoch

Connection = psycopg.Connection[Any]
SCOPES = vault_format.SCOPES
CRED, WG, ORG = SCOPES
TOOLS = ("browser", "mail", "web_request", "ssh", "totp", "test_env", "work_env", "vm_file", "telegram")
"""The tools that use an item without showing it (ADR-101 decision 2; `work_env` the amendment of ADR-904 question 3):
`web_request` (S1b); `work_env` and `test_env` the masked environment of a work VM job and of a test run, `vm_file` the
plain value as a file in either (S1c); `telegram` the owner's Telegram account of `telegram.find` and `telegram.send`
(S2b). Their operations ask `use` at each use."""
VM_TOOLS = ("test_env", "work_env", "vm_file", "ssh")
"""The tools that put an item into a work or test VM or forward it into a work VM job (`ssh`, ADR-904 stage S1d): only
with the owner's release for the task (`set_vm`)."""
RUN_TOOLS = ("test_env", "vm_file")
"""The tools of a `test.run`'s items: the only ones the target of a placed run asks with (`_runs`)."""
VM_KINDS = ("api_key", "login", "secure_note")
"""The kinds a VM tool that places a value may place (their key, password or text); an SSH key is forwarded, never
placed, and a one-time code seed, a certificate or a mailbox never reach a VM (ADR-101 section S1c): reason `kind`."""
SSH_KINDS = ("ssh_key",)
"""The kinds the tool `ssh` forwards as an SSH agent connection (ADR-101 decision 2, stage S1d): reason `kind`."""
SSH_TOOL = "ssh"
SSH_VALID_SECONDS = 5
"""How long the hub's decision on an SSH key holds for the device that forwards it (`valid_seconds` of the use answer,
ADR-904 stage S1d): the device asks again before it answers a message of an agent connection after that time, so a
revocation, the end of the release or a switch to a confirmation takes effect within it, also on an open connection."""
REASONS = ("revoked", "expired", "workgroup", "task", "tool", "owner", "vm", "kind", "confirm")
"""The refusals `refusal` finds, in its order; the tool `telegram` adds those of `telegram.REASONS` for a send."""
MAX_POLICY_WGS = 50
MAX_POLICY_TASKS = 100
MAX_VM_MINUTES = 480
"""The longest release of an item into the VMs of a task: 8 hours (ADR-904 decision 3)."""
MAX_VM_SESSIONS = 16
"""The confirmed sessions one release keeps, the newest (an answer bound of `vault_vm_release.sessions`; ADR-904
decision 9): an older confirmation drops out and its session asks the owner again."""
TELEGRAM_TOOL = telegram.TOOL
"""The tool of `telegram.find` and `telegram.send` (ADR-904 stage S2b): only for the kind `telegram.KIND` (reason
`kind`), with the operation named (`telegram.operation`) and, for a send, the hub's own decision (`telegram.decide`)."""
COLUMNS = (
    "id, scope, scope_id, org_id, kind, version, epoch, header_text, ct, sig, expires_at, policy_wgs, policy_tasks,"
    " policy_tools, policy_set_at, policy_set_by, created_at, created_by, updated_at, updated_by, revoked_at,"
    " revoked_by, vm_task_id, vm_until, vm_set_by, vm_confirm, vm_sessions, send_confirm_by"
)


def tool_kinds(tool: str) -> tuple[str, ...]:
    """The kinds a tool of `VM_TOOLS` may use: `SSH_KINDS` for `ssh`, `VM_KINDS` for the others."""
    return SSH_KINDS if tool == SSH_TOOL else VM_KINDS


@dataclass(frozen=True)
class Collection:
    """A collection: its scope, the scope's ID and the organization it belongs to (None for a personal one)."""

    scope: str
    scope_id: UUID
    org_id: UUID | None


@dataclass(frozen=True)
class Policy:
    """Who may use an item (module docstring)."""

    wgs: tuple[str, ...]
    tasks: tuple[str, ...] | None
    tools: tuple[str, ...] | None

    def json(self) -> dict[str, Any]:
        return {"wgs": list(self.wgs), "tasks": _listed(self.tasks), "tools": _listed(self.tools)}


def _listed(values: tuple[str, ...] | None) -> list[str] | None:
    return None if values is None else list(values)


def _optional(values: object) -> tuple[str, ...] | None:
    return None if values is None else tuple(cast(list[str], values))


@dataclass(frozen=True)
class VmRelease:
    """The owner's release of an item into the work and test VMs of one task until `until` (ADR-904 decision 3)."""

    task_id: UUID
    until: datetime
    set_by: UUID
    confirm: bool = False
    """The owner's optional confirmation per session of the tool `ssh` (ADR-904 decision 9; never a default, E-11)."""
    sessions: tuple[UUID, ...] = ()
    """The sessions the owner confirmed for this release (at most `MAX_VM_SESSIONS`, the newest last)."""

    def json(self) -> dict[str, Any]:
        return {
            "task_id": str(self.task_id),
            "until": format_time(self.until),
            "set_by": str(self.set_by),
            "confirm": self.confirm,
            "sessions": [str(session) for session in self.sessions],
        }

    def serves(self, task: Task, now: datetime) -> bool:
        """The release names the task, has not ended and was set by the task's owner."""
        return self.task_id == task.id and self.until > now and self.set_by == task.owner_id

    def confirmed(self, session_id: UUID) -> bool:
        """The session may use the tool `ssh`: the owner did not switch the confirmation on, or confirmed it."""
        return not self.confirm or session_id in self.sessions


@dataclass(frozen=True)
class Item:
    """A stored item with its routing metadata."""

    id: UUID
    collection: Collection
    kind: str
    version: int
    epoch: int
    header_text: str
    ct: bytes
    sig: bytes
    expires_at: datetime | None
    policy: Policy
    policy_set_at: datetime
    policy_set_by: UUID
    created_at: datetime
    created_by: UUID
    updated_at: datetime
    updated_by: UUID
    revoked_at: datetime | None
    revoked_by: UUID | None
    vm: VmRelease | None = None
    send_confirm_by: UUID | None = None
    """The user every `telegram.send` with the item waits for (the owner's confirmation per message, ADR-904 decision 8,
    stage S2b; None: off)."""

    def meta(self) -> dict[str, Any]:
        """The `vault_item` object of the contracts: the metadata and the sealed record."""
        return {
            "id": str(self.id),
            "scope": self.collection.scope,
            "scope_id": str(self.collection.scope_id),
            "org_id": None if self.collection.org_id is None else str(self.collection.org_id),
            "kind": self.kind,
            "version": self.version,
            "epoch": self.epoch,
            "expires_at": _time(self.expires_at),
            "policy": self.policy.json(),
            "policy_set_at": format_time(self.policy_set_at),
            "created_at": format_time(self.created_at),
            "created_by": str(self.created_by),
            "updated_at": format_time(self.updated_at),
            "updated_by": str(self.updated_by),
            "revoked_at": _time(self.revoked_at),
            "vm": None if self.vm is None else self.vm.json(),
            "send": send_json(self.send_confirm_by),
            "record": record_json(self.header_text, self.ct, self.sig),
        }


def send_json(confirm_by: UUID | None) -> dict[str, Any]:
    """The `vault_send` object of the contracts: the owner's confirmation per message (ADR-904 stage S2b)."""
    return {"confirm": confirm_by is not None, "set_by": None if confirm_by is None else str(confirm_by)}


def _time(moment: datetime | None) -> str | None:
    return None if moment is None else format_time(moment)


def _item(row: Sequence[Any]) -> Item:
    return Item(
        id=row[0],
        collection=Collection(row[1], row[2], row[3]),
        kind=row[4],
        version=row[5],
        epoch=row[6],
        header_text=row[7],
        ct=bytes(row[8]),
        sig=bytes(row[9]),
        expires_at=row[10],
        policy=Policy(tuple(row[11]), _optional(row[12]), _optional(row[13])),
        policy_set_at=row[14],
        policy_set_by=row[15],
        created_at=row[16],
        created_by=row[17],
        updated_at=row[18],
        updated_by=row[19],
        revoked_at=row[20],
        revoked_by=row[21],
        vm=None if row[22] is None else VmRelease(row[22], row[23], row[24], bool(row[25]), tuple(row[26])),
        send_confirm_by=row[27],
    )


# --- collections and rights ---


def collection(connection: Connection, scope: str, scope_id: UUID) -> Collection:
    """The collection of a scope (`404 not_found` for an unknown workgroup or organization)."""
    if scope == CRED:
        return Collection(CRED, scope_id, None)
    if scope == WG:
        org = rights.wg_org(connection, scope_id)
        if org is None:
            raise HubError("not_found")
        return Collection(WG, scope_id, org)
    if connection.execute("SELECT 1 FROM hub.org WHERE id = %s", (scope_id,)).fetchone() is None:
        raise HubError("not_found")
    return Collection(ORG, scope_id, scope_id)


def require(connection: Connection, user: UUID, found: Collection, *, write: bool) -> None:
    """The caller's right on the collection (module docstring); a personal one of another user is `not_found`."""
    if found.scope == CRED:
        if user != found.scope_id:
            raise HubError("not_found")
        return
    if found.scope == WG:
        right = rights.WG_WRITE if write else rights.WG_READ
        rights.require(connection, user, right, wg_id=found.scope_id, write=write)
        return
    right = rights.ORG_ADMIN if write else rights.ORG_MEMBER
    rights.require(connection, user, right, org_id=found.scope_id, write=write)


def current_epoch(connection: Connection, found: Collection) -> int | None:
    """The collection's current key epoch: the owner's `CK`, the workgroup's `WK` or the organization's `OK`."""
    if found.scope == CRED:
        return cred_epoch(connection, str(found.scope_id))
    row = cast(
        tuple[int | None],
        connection.execute(
            "SELECT max(epoch) FROM hub.scope_epoch WHERE scope = %s AND scope_id = %s", (found.scope, found.scope_id)
        ).fetchone(),
    )
    return row[0]


def load(connection: Connection, item_id: UUID, *, lock: bool = False) -> Item | None:
    """The item, None if there is none."""
    suffix = " FOR UPDATE" if lock else ""
    row = connection.execute(f"SELECT {COLUMNS} FROM hub.vault_item WHERE id = %s{suffix}", (item_id,)).fetchone()
    return None if row is None else _item(row)


def readable(connection: Connection, user: UUID, item_id: UUID) -> Item:
    """An item the caller may read, `404 not_found` otherwise."""
    found = load(connection, item_id)
    if found is None:
        raise HubError("not_found")
    require(connection, user, found.collection, write=False)
    return found


def writable(connection: Connection, user: UUID, item_id: UUID) -> Item:
    """An item the caller may change (locked), `404 not_found` for an unknown one, `403 forbidden` without the right
    on a workgroup or organization."""
    found = load(connection, item_id, lock=True)
    if found is None:
        raise HubError("not_found")
    require(connection, user, found.collection, write=True)
    return found


def items_of(connection: Connection, found: Collection, window: paging.Window) -> dict[str, Any]:
    """One page of the items of the collection, newest first (`created_at DESC, id DESC`, keyset paging of
    `agent_hub.events.paging`: a page stays stable while items are added or changed), with `next_before`; no cap - a
    collection holds any number of items (KONZEPT A5), the caller pages.

    `counts` are the figures of the collection the web shows (CONTRIBUTING.md, \"The frontend shows what the database
    holds\"): every item of the collection and the revoked ones among them, counted here over the collection - not over
    the page - so no client counts, in the statement of the page (`agent_hub.events.totals`). They are exact whatever
    the size of the collection, because the web shows them as they are: the index `vault_item_counted` holds all they
    read. The caller's right on the collection (`require`) already decides what it may see, also
    for a personal collection, which is only its owner's (ADR-101 decision 13)."""
    page = totals.read(connection, LISTED, {"scope": found.scope, "scope_id": found.scope_id}, window)
    return {
        "items": [_item(row).meta() for row in page.rows],
        "next_before": page.next_before,
        "counts": {"items": page.total, "revoked": page.figures[0]},
    }


LISTED = totals.Listing(
    table="hub.vault_item",
    columns=COLUMNS,
    where="scope = %(scope)s AND scope_id = %(scope_id)s",
    figures=("revoked_at IS NOT NULL",),
    exact=True,
)
"""The items of a collection: the page is one range of the index `vault_item_collection`, the figures are one of
`vault_item_counted`."""


# --- writes ---


@dataclass(frozen=True)
class Write:
    """One `PUT` of an item."""

    record: Mapping[str, Any]
    expected_version: int
    expires_at: datetime | None


def _audit(
    connection: Connection,
    action: str,
    *,
    actor: tuple[str, UUID],
    now: datetime,
    item: UUID,
    found: Collection,
    detail: Mapping[str, Any],
    **extra: Any,
) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind=actor[0],
            actor_id=actor[1],
            action=action,
            result=extra.pop("result", "ok"),
            org_id=extra.pop("org_id", found.org_id),
            wg_id=extra.pop("wg_id", found.scope_id if found.scope == WG else None),
            target_kind="vault_item",
            target_id=str(item),
            detail=dict(detail),
            **extra,
        ),
    )


def _checked(record: Mapping[str, Any], author: Author) -> dict[str, object]:
    """The record's form and signature; its refusals (`header_invalid`, `non_ascii`, `size_exceeded`,
    `signature_invalid`) are codes of the API as they are."""
    try:
        return vault_format.verify_item(record, author.sig_public)
    except CryptoError as error:
        raise HubError(error.code) from None


def default_policy(found: Collection) -> Policy:
    """The policy of a new item (module docstring)."""
    return Policy((str(found.scope_id),) if found.scope == WG else (), None, None)


def put_item(connection: Connection, *, item_id: UUID, write: Write, author: Author, user: UUID, now: datetime) -> int:
    """Store a version of an item (module docstring); the stored version."""
    header = _checked(write.record, author)
    if header["id"] != str(item_id):
        raise HubError("request_invalid", detail={"pointers": ["/record/header/id"]})
    found = collection(connection, str(header["scope"]), UUID(str(header["scope_id"])))
    require(connection, user, found, write=True)
    if header["author"] != str(author.id):
        raise HubError("header_invalid")
    connection.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", (f"vault:{found.scope_id}",))
    if header["epoch"] != current_epoch(connection, found):
        raise HubError("epoch_stale")
    if header["version"] != write.expected_version + 1:
        raise HubError("request_invalid", detail={"pointers": ["/record/header/version"]})
    content = (canonical(header).decode("ascii"), b64u_decode(write.record["ct"]), b64u_decode(write.record["sig"]))
    stored = load(connection, item_id, lock=True)
    if stored is not None and (stored.collection.scope, stored.collection.scope_id, stored.kind) != (
        found.scope,
        found.scope_id,
        header["kind"],
    ):
        raise HubError("id_conflict")
    if stored is not None and stored.revoked_at is not None:
        raise HubError("conflict", detail={"reason": "revoked"})
    if stored is not None and (stored.header_text, stored.ct, stored.sig, stored.expires_at) == (
        *content,
        write.expires_at,
    ):
        unchanged()
        return stored.version
    current = 0 if stored is None else stored.version
    if write.expected_version != current:
        raise HubError("version_conflict", detail={"expected": current})
    version = write.expected_version + 1
    if stored is None:
        _insert(connection, item_id, found=found, header=header, content=content, write=write, author=author, now=now)
    else:
        connection.execute(
            "UPDATE hub.vault_item SET version = %s, epoch = %s, header_text = %s, ct = %s, sig = %s,"
            " expires_at = %s, updated_at = %s, updated_by = %s WHERE id = %s",
            (version, header["epoch"], *content, write.expires_at, now, author.id, item_id),
        )
    detail = {"scope": found.scope, "kind": header["kind"], "version": version}
    _audit(connection, "vault.put", actor=author.actor, now=now, item=item_id, found=found, detail=detail)
    return version


def _insert(
    connection: Connection,
    item_id: UUID,
    *,
    found: Collection,
    header: Mapping[str, object],
    content: tuple[str, bytes, bytes],
    write: Write,
    author: Author,
    now: datetime,
) -> None:
    policy = default_policy(found)
    connection.execute(
        f"INSERT INTO hub.vault_item ({COLUMNS}) VALUES"
        " (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s,"
        " NULL, NULL, NULL, NULL, NULL, false, '{}', NULL)",
        (
            item_id,
            found.scope,
            found.scope_id,
            found.org_id,
            header["kind"],
            header["version"],
            header["epoch"],
            *content,
            write.expires_at,
            Jsonb(list(policy.wgs)),
            None,
            None,
            now,
            author.id,
            now,
            author.id,
            now,
            author.id,
        ),
    )


def owner_only(connection: Connection, wg: UUID | str, owner: UUID) -> bool:
    """ADR-904 decision 13: the workgroup belongs to the owner's private organization (`hosted.in_private_org`, the
    check of the hosted orchestrator: private, created by the owner, no other user a member) and the owner is the only
    one with write access there now (an unknown workgroup never): the owner writes it, and no active write release to
    support (ADR-096, `hub.support_release` with `write`, which gives the support people `wg:write`) exists."""
    return hosted.in_private_org(connection, owner, wg) and sole_writer(connection, wg, owner)


def vm_writer(connection: Connection, found: Collection, wg: UUID | str, owner: UUID) -> bool:
    """The writer rule of a release into the VMs of a task (ADR-904 decision 3): a personal item only in a workgroup of
    the owner's private organization where the owner alone writes (`owner_only`, decision 13); a workgroup's or
    organization's item wherever the owner alone writes the task's workgroup (`sole_writer`), also in a team
    organization."""
    return owner_only(connection, wg, owner) if found.scope == CRED else sole_writer(connection, wg, owner)


def sole_writer(connection: Connection, wg: UUID | str, owner: UUID) -> bool:
    """The owner is the only member with write access to the workgroup now and no active write release to support
    exists (ADR-096) - in any organization; the release of a workgroup's or organization's item into the VMs of a task
    needs it (ADR-904 decision 3), a personal item `owner_only` (decision 13)."""
    released = connection.execute(
        "SELECT 1 FROM hub.support_release WHERE wg_id = %s AND access = 'write'", (wg,)
    ).fetchone()
    if released is not None:
        return False
    writers = connection.execute(
        "SELECT a.user_id FROM hub.wg_access a JOIN hub.wg w ON w.id = a.wg_id"
        " JOIN hub.org_member m ON m.org_id = w.org_id AND m.principal_id = a.user_id AND m.removed_seq IS NULL"
        " WHERE a.wg_id = %s AND a.access = 'write' AND a.revoked_seq IS NULL",
        (wg,),
    ).fetchall()
    return [row[0] for row in writers] == [owner]


def _distinct(values: Sequence[str] | None, pointer: str) -> None:
    if values is not None and len(set(values)) != len(values):
        raise HubError("request_invalid", detail={"pointers": [pointer]})


def check_policy(connection: Connection, found: Collection, policy: Policy) -> None:
    """The workgroups and tasks a policy may name (module docstring)."""
    _distinct(policy.wgs, "/policy/wgs")
    _distinct(policy.tasks, "/policy/tasks")
    _distinct(policy.tools, "/policy/tools")
    for wg in policy.wgs:
        if found.scope == CRED:
            if not owner_only(connection, wg, found.scope_id):
                raise HubError("forbidden")
        elif (found.scope == WG and wg != str(found.scope_id)) or (
            found.scope == ORG and rights.wg_org(connection, wg) != found.org_id
        ):
            raise HubError("request_invalid", detail={"pointers": ["/policy/wgs"]})
    if policy.tasks:
        row = cast(
            tuple[int],
            connection.execute(
                "SELECT count(*) FROM hub.task WHERE id = ANY(%s::uuid[]) AND wg_id = ANY(%s::uuid[])",
                (list(policy.tasks), list(policy.wgs)),
            ).fetchone(),
        )
        if row[0] != len(policy.tasks):
            raise HubError("request_invalid", detail={"pointers": ["/policy/tasks"]})


def set_policy(connection: Connection, item: Item, policy: Policy, actor: tuple[str, UUID], now: datetime) -> None:
    """Replace the policy of an item that is not revoked (`409 conflict`, reason `revoked`); an unchanged policy is an
    idempotent repeat."""
    if item.revoked_at is not None:
        raise HubError("conflict", detail={"reason": "revoked"})
    check_policy(connection, item.collection, policy)
    if policy == item.policy:
        unchanged()
        return
    connection.execute(
        "UPDATE hub.vault_item SET policy_wgs = %s, policy_tasks = %s, policy_tools = %s, policy_set_at = %s,"
        " policy_set_by = %s WHERE id = %s",
        (
            Jsonb(list(policy.wgs)),
            None if policy.tasks is None else Jsonb(list(policy.tasks)),
            None if policy.tools is None else Jsonb(list(policy.tools)),
            now,
            actor[1],
            item.id,
        ),
    )
    detail = {
        "wgs": len(policy.wgs),
        "tasks": None if policy.tasks is None else len(policy.tasks),
        "tools": None if policy.tools is None else ",".join(policy.tools),
    }
    _audit(connection, "vault.policy", actor=actor, now=now, item=item.id, found=item.collection, detail=detail)


def revoke(connection: Connection, item: Item, actor: tuple[str, UUID], now: datetime) -> datetime:
    """Mark an item revoked (a repeat answers the first revocation)."""
    if item.revoked_at is not None:
        unchanged()
        return item.revoked_at
    connection.execute(
        "UPDATE hub.vault_item SET revoked_at = %s, revoked_by = %s WHERE id = %s", (now, actor[1], item.id)
    )
    detail = {"kind": item.kind, "version": item.version}
    _audit(connection, "vault.revoke", actor=actor, now=now, item=item.id, found=item.collection, detail=detail)
    return now


def task_of(connection: Connection, task_id: UUID) -> Task | None:
    """The task with its organization, workgroup and owner, None for an unknown one."""
    row = connection.execute("SELECT id, org_id, wg_id, owner_id FROM hub.task WHERE id = %s", (task_id,)).fetchone()
    return None if row is None else Task(row[0], row[1], row[2], row[3])


def set_vm(
    connection: Connection,
    item: Item,
    task_id: UUID | None,
    *,
    minutes: int,
    user: UUID,
    now: datetime,
    confirm: bool = False,
) -> VmRelease | None:
    """Release the item (writable by `user`) into the work and test VMs of one task for `minutes`, or end its release
    (`task_id` None); the release now (module docstring). `confirm` switches on the owner's confirmation per session of
    the tool `ssh` (ADR-904 decision 9, `confirm_session`); a new release starts without confirmed sessions. A revoked
    item is `409 conflict` (`revoked`)."""
    if item.revoked_at is not None:
        raise HubError("conflict", detail={"reason": "revoked"})
    actor = ("user", user)
    if task_id is None:
        if item.vm is None:
            unchanged()
            return None
        connection.execute(
            "UPDATE hub.vault_item SET vm_task_id = NULL, vm_until = NULL, vm_set_by = NULL, vm_set_at = %s,"
            " vm_confirm = false, vm_sessions = '{}' WHERE id = %s",
            (now, item.id),
        )
        detail: dict[str, Any] = {"released": False, "minutes": None, "confirm": None}
        _audit(connection, "vault.vm", actor=actor, now=now, item=item.id, found=item.collection, detail=detail)
        return None
    task = task_of(connection, task_id)
    if task is None:
        raise HubError("not_found")
    if task.owner_id != user or not vm_writer(connection, item.collection, task.wg_id, user):
        raise HubError("forbidden")
    release = VmRelease(task.id, now + timedelta(minutes=minutes), user, confirm)
    connection.execute(
        "UPDATE hub.vault_item SET vm_task_id = %s, vm_until = %s, vm_set_by = %s, vm_set_at = %s, vm_confirm = %s,"
        " vm_sessions = '{}' WHERE id = %s",
        (release.task_id, release.until, release.set_by, now, confirm, item.id),
    )
    detail = {"released": True, "minutes": minutes, "confirm": confirm}
    _audit(
        connection,
        "vault.vm",
        actor=actor,
        now=now,
        item=item.id,
        found=item.collection,
        detail=detail,
        task_id=task.id,
    )
    return release


def session_vm_only(item: Item) -> bool:
    """Whether the tool `ssh` may serve the item only in a work VM of the asking session alone: its release asks for a
    confirmation per session (decision of the main agent of stage S1d on ADR-904 decision 9 - in a task VM every main
    session of the task could use the agent socket of a confirmed session's job). The device carries it out."""
    return item.vm is not None and item.vm.confirm


def confirm_session(connection: Connection, item: Item, session_id: UUID, *, user: UUID, now: datetime) -> VmRelease:
    """The owner's confirmation of one session of the released task for the tool `ssh` (ADR-904 decision 9): only the
    owner who set the release (`403 forbidden`), only while the release has not ended (`409 conflict`, `vm`), only a
    session of the released task that has not ended (`404 not_found`); a revoked item is `409 conflict` (`revoked`).
    The release keeps the newest `MAX_VM_SESSIONS` confirmations; a repeated one changes nothing. Audited as
    `vault.confirm` with the task and the session, never content."""
    if item.revoked_at is not None:
        raise HubError("conflict", detail={"reason": "revoked"})
    release = item.vm
    if release is None or release.until <= now:
        raise HubError("conflict", detail={"reason": "vm"})
    if release.set_by != user:
        raise HubError("forbidden")
    row = connection.execute("SELECT task_id, state FROM hub.session WHERE id = %s", (session_id,)).fetchone()
    if row is None or row[0] != release.task_id or row[1] in FINAL:
        raise HubError("not_found")
    if session_id in release.sessions:
        unchanged()
        return release
    sessions = (*release.sessions, session_id)[-MAX_VM_SESSIONS:]
    connection.execute("UPDATE hub.vault_item SET vm_sessions = %s WHERE id = %s", (list(sessions), item.id))
    _audit(
        connection,
        "vault.confirm",
        actor=("user", user),
        now=now,
        item=item.id,
        found=item.collection,
        detail={"sessions": len(sessions), "confirm": release.confirm},
        task_id=release.task_id,
        session_id=session_id,
    )
    return replace(release, sessions=sessions)


# --- use ---


@dataclass(frozen=True)
class Task:
    """The task an item is asked for: its organization, workgroup and owner."""

    id: UUID
    org_id: UUID
    wg_id: UUID
    owner_id: UUID


def refusal(
    connection: Connection, item: Item, task: Task, tool: str, now: datetime, *, session_id: UUID
) -> str | None:
    """Why the item may not be used for the task and tool (`REASONS`, the first that applies), None when it may. A
    personal item is checked again as at its release (`owner`): the task is its owner's, and the task's workgroup is
    one of the owner's private organization - private, created by the owner, no other user a member - in which the
    owner is the only member with write access now (`owner_only`, ADR-904 decision 13). A tool of `VM_TOOLS` needs the
    item's release for the task (`vm`, ADR-904 decision 3): it names the task, has not ended, was set by the task's
    owner, and the task's workgroup still has no other writer (`vm_writer`); and only for a kind of `tool_kinds`
    (`kind`); the tool `telegram` only for a `telegram_account` (`kind`, ADR-904 stage S2b). The tool `ssh` of a release
    with the owner's confirmation switched on serves only a session the owner confirmed (`confirm`, ADR-904 decision
    9)."""
    policy = item.policy
    checks: tuple[Callable[[], bool], ...] = (
        lambda: item.revoked_at is not None,
        lambda: item.expires_at is not None and item.expires_at <= now,
        lambda: str(task.wg_id) not in policy.wgs,
        lambda: policy.tasks is not None and str(task.id) not in policy.tasks,
        lambda: policy.tools is not None and tool not in policy.tools,
        lambda: (
            item.collection.scope == CRED
            and (task.owner_id != item.collection.scope_id or not owner_only(connection, task.wg_id, task.owner_id))
        ),
        lambda: (
            tool in VM_TOOLS
            and (
                item.vm is None
                or not item.vm.serves(task, now)
                or not vm_writer(connection, item.collection, task.wg_id, task.owner_id)
            )
        ),
        lambda: (
            (tool in VM_TOOLS and item.kind not in tool_kinds(tool))
            or (tool == TELEGRAM_TOOL and item.kind != telegram.KIND)
        ),
        lambda: tool == SSH_TOOL and item.vm is not None and not item.vm.confirmed(session_id),
    )
    return next((reason for reason, check in zip(REASONS, checks, strict=True) if check()), None)


def session(
    connection: Connection,
    view: DeviceView,
    device: UUID,
    session_id: str,
    root_key: bytes,
    *,
    runs: Callable[[UUID], bool] | None = None,
) -> Task:
    """`device:session`: the task of a session that has not ended (`404 not_found`; module docstring). A session on a
    platform device is answered only to a valid central executor that serves its workgroup (rule E-62, the shape of
    `tasks.completion._links`), never to the runner device it runs on; a session on a device of an
    organization to that device (`own_session`, any depth; ADR-538 section 6, D-538-1) and, with `runs`, to another
    device for which it is true for the session's organization: the target of the placed test run (`_runs`)."""
    row = connection.execute(
        "SELECT s.state, t.owner_id, d.kind, s.org_id, s.wg_id, s.task_id, s.device_id FROM hub.session s"
        " JOIN hub.task t ON t.id = s.task_id LEFT JOIN hub.device d ON d.id = s.device_id WHERE s.id = %s",
        (session_id,),
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    if row[2] == "platform":
        if not (view.reads_wg(row[4]) and central.is_executor(connection, device, root_key)):
            raise HubError("forbidden")
    elif row[6] == device or runs is None or not view.reads_wg(row[4]) or not runs(row[3]):
        own_session(connection, view, device, session_id, main=False)
    if row[0] in FINAL:
        raise HubError("not_found")
    return Task(row[5], row[3], row[4], row[1])


def _runs(
    connection: Connection, item_id: UUID, *, device: UUID, session_id: str, tool: str, now: datetime
) -> Callable[[UUID], bool] | None:
    """Whether the device may ask for the item as the target of a placed test run of the session (module docstring
    "Use"), asked with the session's organization; None for a tool no test run uses."""
    if tool not in RUN_TOOLS:
        return None
    return lambda org: runplace.opens_item(
        connection, item_id, device=device, session_id=UUID(session_id), org=org, now=now
    )


def holds_key(connection: Connection, device: UUID, found: Collection, root_key: bytes) -> bool:
    """Whether the device holds the collection's key (module docstring)."""
    if found.scope == CRED:
        return holds(connection, device, found.scope_id, root_key)
    if found.scope == WG:
        return rights.device_assigned(connection, found.scope_id, device)
    return rights.org_role(connection, found.scope_id, device) == "device"


@dataclass(frozen=True)
class Use:
    """The hub's answer to one use: the item, the reason of a refusal (None: allowed) and, for the tool `telegram`,
    the time the hub holds a `telegram.send` until (None: act now; ADR-904 stage S2b)."""

    item: Item
    reason: str | None
    held_until: datetime | None = None


def use(
    connection: Connection,
    item_id: UUID,
    *,
    view: DeviceView,
    device: UUID,
    session_id: str,
    tool: str,
    now: datetime,
    root_key: bytes,
    operation_id: str | None = None,
    effects: Effects,
) -> Use:
    """The item for one use and the reason of a refusal (None: allowed), audited as `vault.use` (module docstring).
    The tool `telegram` names its operation (`request_invalid` without one; `telegram.operation`) and a send gets the
    hub's own decision on top (`telegram.decide`): a held send is audited once, when the hub starts to hold it.
    `effects`: what a new hold changes of the task, sent after the commit."""
    runs = _runs(connection, item_id, device=device, session_id=session_id, tool=tool, now=now)
    task = session(connection, view, device, session_id, root_key, runs=runs)
    op = None
    if tool == TELEGRAM_TOOL:
        if operation_id is None:
            raise HubError("request_invalid", detail={"pointers": ["/operation_id"]})
        op = telegram.operation(connection, device, session_id, operation_id)
    item = load(connection, item_id)
    if item is None or not holds_key(connection, device, item.collection, root_key):
        raise HubError("not_found")
    reason = refusal(connection, item, task, tool, now, session_id=UUID(session_id))
    held, new = None, True
    detail: dict[str, Any] = {"tool": tool}
    if op is not None:
        detail["operation_id"] = str(op.id)
        if reason is None:
            reason, held, new = telegram.decide(connection, item.id, item.send_confirm_by, op, now)
        if held is not None:
            detail["held"] = True
    if reason is not None:
        detail["reason"] = reason
    if new:
        ok = reason is None
        _audit_use(connection, item, task, device=device, session_id=session_id, now=now, detail=detail, ok=ok)
        if held is not None:
            hold.waits_changed(connection, task.id, now, effects)
    return Use(item, reason, held)


def _audit_use(
    connection: Connection,
    item: Item,
    task: Task,
    *,
    device: UUID,
    session_id: str,
    now: datetime,
    detail: dict[str, Any],
    ok: bool,
) -> None:
    _audit(
        connection,
        "vault.use",
        actor=("device", device),
        now=now,
        item=item.id,
        found=item.collection,
        detail=detail,
        result="ok" if ok else "denied",
        org_id=task.org_id,
        wg_id=task.wg_id,
        task_id=task.id,
        session_id=UUID(session_id),
        device_id=device,
    )
