"""The hub's decisions on writing to a mailbox (ADR-904 stage S2a, decisions 8 and 13; rule E-76; 03-api.md sections
4.8 and 6.1).

The operations `mail.draft`, `mail.send` and `mail.label` act on a mailbox released to the session's workgroup
(ADR-099). The device that executes one - for a session on a platform device the central executor (rule E-62) - opens
the mailbox record and signs in, but it decides nothing (rule E-76): before it acts it asks the hub (`use`), and the
hub answers from what it stores.

**Settings** (`set_write`, `write_of`; `hub.mailbox_write`): per mailbox its owner chooses
- `business`: a business mailbox serves every task of a workgroup it is released to, as ADR-099 releases it for
  `mail.find`; without it the mailbox is personal - the owner's credential record, a personal connection under E-72
  point 1B - and serves only the owner's own tasks in a workgroup of the owner's private organization in which the owner
  is the only member with write access and that has no write release to support (`vault.store.owner_only`, the same
  rule as a personal vault item, decision 13);
- `confirm`: every `mail.send` waits for the owner's confirmation of that message (decision 8). An optional setting,
  off by default (E-11): a mailbox without a row has both off. Audited as `mail.settings`.

**Use** (`use`, `POST /v1/device/mailboxes/{id}/write-use`): in this order
1. the session (`vault.store.session`: for a session on a platform device only a valid central executor that serves
   its workgroup, for a session on a device of an organization only that device; a session that ended `404`);
2. the operation: a `mail.draft`, `mail.send` or `mail.label` of that session, `accepted` or `executing`, executed by
   the asking device (its routed `executor_id`, else the device it was registered on) - `404 not_found` otherwise, an
   unknown and a foreign operation look alike (the form of `loki.service`);
3. the mailbox: a `mailbox` record (`404 not_found` otherwise);
4. `workgroup`: the release mirror names the task's workgroup and the owner has access to it now (the device checks the
   sealed release itself, ADR-099 section 3);
5. `owner`: a personal mailbox (module text above) for another person's task or outside such a workgroup;
6. for `mail.send`: a send held before is answered from its hold, whatever `confirm` says now (switching it off never
   releases a held, declined or expired send); for a first ask with `confirm` on: the owner's confirmation of this
   operation for this mailbox, in the one hold of a send that stage S2b keeps for `telegram.send`
   (`agent_hub.vault.hold`, subject `mailbox`, keyed by operation and
   mailbox, so each mailbox's owner confirms an own hold: a use of the same operation for another mailbox never borrows
   another owner's confirmation). None yet: the hub stores one for the mailbox's owner, waiting until
   `hold.CONFIRM_SECONDS` later, and answers `held_until` with `retry_after_seconds` (`hold.ASK_AGAIN_SECONDS`): the
   device acts nothing and asks again after that long - the hub, not the device, sets the schedule (rule E-76). While
   it waits: `held_until`. Confirmed: the device sends. Declined: `declined`. Not decided in time: `unconfirmed`.
A refusal (`REASONS`) is answered `403 forbidden` with the reason after the commit, so its audit row stays. Every
decision is audited as `mail.use` - a held send once, when the hub starts to hold it - never content.

**Confirmation**: the owner lists the held sends together with the held Telegram messages
(`GET /v1/me/vault-confirmations`, subject `mailbox`) and confirms or declines one through the same path
(`PUT /v1/vault/items/{id}/confirmations/{operation}` with the mailbox as `{id}`; `agent_hub.vault.hold`); the message
itself is in the operation's sealed parameters, which the owner opens as a member of the workgroup (the agent tool
shows recipients, subject and body, `vault held`). The `confirm` setting switches the hold on for the owner as
`PUT /v1/vault/items/{id}/send` does for a writer of a Telegram account item: every later send waits for that user,
here always the mailbox's owner. Audited as `mail.confirm`.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.credentials.records import MAILBOX, Identity, load_identity
from agent_hub.device.access import DeviceView
from agent_hub.errors import HubError
from agent_hub.orgs.rights import wg_access
from agent_hub.sessions.effects import Effects
from agent_hub.vault import hold
from agent_hub.vault import store as vault_store

Connection = psycopg.Connection[Any]
WRITE_TYPES = {"mail.draft": "draft", "mail.send": "send", "mail.label": "label"}
"""The operation types that write to a mailbox and the name of each in the audit."""
SEND = "mail.send"
OPEN_STATES = hold.OPEN_STATES
REASONS = ("workgroup", "owner", "declined", "unconfirmed")


@dataclass(frozen=True)
class Write:
    """The owner's settings of the writing operations on one mailbox (module docstring)."""

    business: bool = False
    confirm: bool = False

    def as_json(self) -> dict[str, bool]:
        return {"business": self.business, "confirm": self.confirm}


def write_of(connection: Connection, record_id: UUID) -> Write:
    """The settings of the mailbox (both off without a row)."""
    row = connection.execute(
        "SELECT business, confirm FROM hub.mailbox_write WHERE credential_id = %s", (record_id,)
    ).fetchone()
    return Write() if row is None else Write(bool(row[0]), bool(row[1]))


def writes_of(connection: Connection, user: UUID) -> dict[UUID, Write]:
    """The settings of every mailbox of the user that has a row."""
    rows = connection.execute(
        "SELECT credential_id, business, confirm FROM hub.mailbox_write WHERE owner_id = %s", (user,)
    ).fetchall()
    return {row[0]: Write(bool(row[1]), bool(row[2])) for row in rows}


def set_write(connection: Connection, identity: Identity, write: Write, *, now: datetime) -> Write:
    """Replace the settings of an own mailbox (a repeat changes nothing), audited as `mail.settings`."""
    if write_of(connection, identity.id) == write:
        unchanged()
        return write
    owner = identity.owner.id
    connection.execute(
        "INSERT INTO hub.mailbox_write (credential_id, owner_id, business, confirm, set_at) VALUES (%s, %s, %s, %s, %s)"
        " ON CONFLICT (credential_id) DO UPDATE SET business = EXCLUDED.business, confirm = EXCLUDED.confirm,"
        " set_at = EXCLUDED.set_at",
        (identity.id, owner, write.business, write.confirm, now),
    )
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=owner,
            action="mail.settings",
            result="ok",
            target_kind="credential",
            target_id=str(identity.id),
            detail=write.as_json(),
        ),
    )
    return write


# --- use ---


@dataclass(frozen=True)
class Operation:
    """A writing mail operation of a session (module docstring, step 2) with its task's owner."""

    id: UUID
    type: str
    org_id: UUID
    wg_id: UUID
    task_id: UUID
    session_id: UUID
    task_owner: UUID

    def held(self) -> hold.Operation:
        return hold.Operation(self.id, self.org_id, self.wg_id, self.task_id, self.session_id)


OPERATION = (
    "SELECT o.id, o.type, o.org_id, o.wg_id, o.task_id, o.session_id, t.owner_id FROM hub.operation o"
    " JOIN hub.task t ON t.id = o.task_id WHERE o.id = %s AND o.session_id = %s AND o.type = ANY(%s)"
    " AND o.state = ANY(%s) AND COALESCE(o.executor_id, o.device_id) = %s"
)


def _operation(connection: Connection, device: UUID, session_id: str, operation_id: str) -> Operation:
    """Step 2 of the module docstring."""
    row = connection.execute(
        OPERATION, (operation_id, session_id, list(WRITE_TYPES), list(OPEN_STATES), device)
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    return Operation(*row)


def _released(connection: Connection, record_id: UUID, wg: UUID) -> bool:
    row = connection.execute("SELECT wgs FROM hub.mailbox_use WHERE credential_id = %s", (record_id,)).fetchone()
    return row is not None and str(wg) in row[0]


def _held(
    connection: Connection, identity: Identity, op: Operation, write: Write, now: datetime
) -> tuple[str | None, datetime | None]:
    """Step 6 of the module docstring: (reason, held until) of a `mail.send`. A send held before is answered from its
    hold whatever the setting says now (as S2b's `telegram.decide`): switching `confirm` off never releases a held,
    declined or expired send; the setting decides only whether a first ask is held."""
    row = hold.held(connection, op.id, identity.id)
    if row is not None:
        reason, until, _new = hold.asked_again(row, now)
        return reason, until
    if not write.confirm:
        return None, None
    owner = identity.owner.id
    return None, hold.hold(connection, op.held(), hold.MAILBOX, identity.id, confirm_by=owner, now=now)


def decide(
    connection: Connection, identity: Identity, op: Operation, now: datetime
) -> tuple[str | None, datetime | None]:
    """Steps 4 to 6 of the module docstring: (reason of a refusal, held until)."""
    owner = identity.owner.id
    if not _released(connection, identity.id, op.wg_id) or wg_access(connection, op.wg_id, owner) is None:
        return "workgroup", None
    write = write_of(connection, identity.id)
    if not write.business and (op.task_owner != owner or not vault_store.owner_only(connection, op.wg_id, owner)):
        return "owner", None
    if op.type != SEND:
        return None, None
    return _held(connection, identity, op, write, now)


def use(
    connection: Connection,
    record_id: UUID,
    *,
    view: DeviceView,
    device: UUID,
    session_id: str,
    operation_id: str,
    now: datetime,
    root_key: bytes,
    effects: Effects,
) -> tuple[str | None, datetime | None]:
    """The hub's decision on one use (module docstring): the reason of a refusal or None, and the time the hub holds a
    `mail.send` until (None: act now). `effects`: what a new hold changes of the task, sent after the commit."""
    vault_store.session(connection, view, device, session_id, root_key)
    op = _operation(connection, device, session_id, operation_id)
    identity = load_identity(connection, record_id, MAILBOX)
    if identity is None:
        raise HubError("not_found")
    hold.lock(connection, identity.id)  # two first asks at once: the second waits and finds the first one's hold
    asked = connection.execute(
        "SELECT 1 FROM hub.vault_send WHERE operation_id = %s AND subject_id = %s", (op.id, identity.id)
    ).fetchone()
    reason, held = decide(connection, identity, op, now)
    if held is not None and asked is not None:
        return None, held  # the hold was audited when it started
    detail: dict[str, Any] = {"operation_id": str(op.id), "action": WRITE_TYPES[op.type]}
    if reason is not None:
        detail["reason"] = reason
    if held is not None:
        detail["held"] = True
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="device",
            actor_id=device,
            action="mail.use",
            result="ok" if reason is None else "denied",
            org_id=op.org_id,
            wg_id=op.wg_id,
            task_id=op.task_id,
            session_id=op.session_id,
            device_id=device,
            target_kind="credential",
            target_id=str(identity.id),
            detail=detail,
        ),
    )
    if held is not None:
        hold.waits_changed(connection, op.task_id, now, effects)
    return reason, held
