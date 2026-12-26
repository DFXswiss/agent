"""The mailboxes of a user with their release mirror (ADR-099 sections 2 and 3; 03-api.md section 4.8).

A mailbox is a `mailbox` credential record (`agent_hub.credentials.records`, kind `MAILBOX`). The **primary** record
is the mailbox of the automatic login that the endpoints from before address; a user's first mailbox becomes primary,
further ones never do. Every record of the owner is read, written and deleted by its ID here.

- `mailbox_meta(identity, use, write)`: the `mailbox_meta` object (no owner kind: the owner is always a user), with the
  owner's settings of the writing operations (`writing.Write`, ADR-904 stage S2a).
- `answer(identity)`: the body of `GET /v1/mailboxes/{id}`.
- `own(connection, record_id, user)`: the caller's record, `404 not_found` for anything else (the existence of
  another person's record does not leak).
- `rows_for(connection, user)`: `GET /v1/me/mailboxes` - every record of the user, newest change first (then ID
  descending), each with its release mirror (null when it is released nowhere) and its writing settings;
  `page_for(connection, user, window)` one page of them with the total.
- `set_use(...)`: the plaintext mirror of the sealed release: replaced, or removed when it names no workgroup. Every
  named workgroup must be one where the owner has access now (`403 forbidden` otherwise; the runner checks the
  explicit access again at every read, ADR-099 section 3).
- `released_to(connection, device, wg)`: the records whose mirror names the workgroup and whose owner's `CK` the device
  holds (`GET /v1/device/mailboxes`), newest change first, at most `MAX_RELEASED`.
- `device_use_allowed(...)`: whether a device may use a mailbox's provider sign-in for an open `mail.find` and store
  the next version after a rotated refresh token (`POST /v1/device/mailboxes/{id}/use`, `PUT
  /v1/device/mailboxes/{id}`, ADR-904 stage S2c).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb

from agent_hub.central import store as central
from agent_hub.credentials.eligibility import is_eligible
from agent_hub.credentials.records import IDENTITY_COLUMNS, MAILBOX, Identity, identity_of, load_identity, record_json
from agent_hub.crypto.encoding import format_time
from agent_hub.errors import HubError
from agent_hub.events import paging, totals
from agent_hub.mailboxes.writing import Write, writes_of
from agent_hub.orgs.rights import wg_access

Connection = psycopg.Connection[Any]
MAX_RELEASED = 200
"""At most this many records answered to a device for one workgroup (the contract's bound)."""


def mailbox_meta(identity: Identity, use: list[str] | None, write: Write | None = None) -> dict[str, Any]:
    """The `mailbox_meta` object."""
    return {
        "id": str(identity.id),
        "owner_id": str(identity.owner.id),
        "primary": identity.primary,
        "version": identity.version,
        "epoch": identity.epoch,
        "created_at": format_time(identity.created_at),
        "updated_at": format_time(identity.updated_at),
        "use": None if use is None else {"wgs": use},
        "write": (write or Write()).as_json(),
    }


def answer(identity: Identity) -> dict[str, Any]:
    """The body of a read of one record."""
    return {
        "owner_id": str(identity.owner.id),
        "primary": identity.primary,
        "record": record_json(identity.header_text, identity.ct, identity.sig),
    }


def own(connection: Connection, record_id: UUID, user: UUID) -> Identity:
    """The caller's mailbox record, `404 not_found` otherwise."""
    identity = load_identity(connection, record_id, MAILBOX)
    if identity is None or identity.owner.id != user:
        raise HubError("not_found")
    return identity


def rows_for(connection: Connection, user: UUID) -> list[dict[str, Any]]:
    """`GET /v1/me/mailboxes` (module docstring)."""
    uses = {
        row[0]: [str(wg) for wg in row[1]]
        for row in connection.execute(
            "SELECT credential_id, wgs FROM hub.mailbox_use WHERE owner_id = %s", (user,)
        ).fetchall()
    }
    rows = connection.execute(
        f"SELECT {IDENTITY_COLUMNS} FROM hub.credential WHERE owner_id = %s AND kind = %s"
        " ORDER BY updated_at DESC, id DESC",
        (user, MAILBOX),
    ).fetchall()
    found = [identity_of(row) for row in rows]
    writes = writes_of(connection, user)
    return [mailbox_meta(identity, uses.get(identity.id), writes.get(identity.id)) for identity in found]


LISTED = totals.Listing(
    table="hub.credential", columns=IDENTITY_COLUMNS, where="kind = 'mailbox' AND owner_id = %(owner)s", at="updated_at"
)
"""The mailboxes of a user: one range of the partial index `credential_owner_mailbox`."""


def page_for(connection: Connection, user: UUID, window: paging.Window) -> dict[str, Any]:
    """`GET /v1/me/mailboxes` with `before` or `limit`: one page of `rows_for` with the total of the user's mailboxes
    (`agent_hub.events.totals`); the mirrors and the writing settings are read for the page's records alone."""
    page = totals.read(connection, LISTED, {"owner": user}, window)
    found = [identity_of(row) for row in page.rows]
    rows = connection.execute(
        "SELECT i.id, u.wgs, w.business, w.confirm FROM unnest(%s::uuid[]) AS i(id)"
        " LEFT JOIN hub.mailbox_use u ON u.credential_id = i.id"
        " LEFT JOIN hub.mailbox_write w ON w.credential_id = i.id",
        ([identity.id for identity in found],),
    ).fetchall()
    settings = {row[0]: row[1:] for row in rows}
    mailboxes = []
    for identity in found:
        wgs, business, confirm = settings[identity.id]
        use = None if wgs is None else [str(wg) for wg in wgs]
        mailboxes.append(mailbox_meta(identity, use, Write(bool(business), bool(confirm))))
    return {"mailboxes": mailboxes, **page.extra()}


def set_use(connection: Connection, record_id: UUID, owner: UUID, *, wgs: list[str], now: datetime) -> None:
    """The mirror of a mailbox's sealed release (module docstring). Every write of the record sends the mirror again:
    the same workgroups change nothing, so `set_at` stays the time they were released (rule E-66, task 01a2699c)."""
    if not wgs:
        connection.execute("DELETE FROM hub.mailbox_use WHERE credential_id = %s", (record_id,))
        return
    if any(wg_access(connection, wg, owner) is None for wg in wgs):
        raise HubError("forbidden")
    connection.execute(
        "INSERT INTO hub.mailbox_use (credential_id, owner_id, wgs, set_at) VALUES (%s, %s, %s, %s)"
        " ON CONFLICT (credential_id) DO UPDATE SET wgs = EXCLUDED.wgs, set_at = EXCLUDED.set_at"
        " WHERE hub.mailbox_use.wgs IS DISTINCT FROM EXCLUDED.wgs",
        (record_id, owner, Jsonb(sorted(set(wgs))), now),
    )


RELEASED = (
    f"SELECT {', '.join('c.' + column.strip() for column in IDENTITY_COLUMNS.split(','))}"
    " FROM hub.mailbox_use u JOIN hub.credential c ON c.id = u.credential_id AND c.kind = 'mailbox'"
    " WHERE u.wgs ? %s ORDER BY c.updated_at DESC, c.id DESC"
)


OPEN_FIND = (
    "SELECT wg_id, device_id, executor_id FROM hub.operation"
    " WHERE id = %s AND type = 'mail.find' AND state IN ('accepted', 'executing')"
)


def _executes(connection: Connection, operation: UUID, device: UUID, root_key: bytes) -> UUID | None:
    """The workgroup of the open `mail.find` `operation` when `device` is the one rule E-62 lets execute it with a
    credential, else None: for a session on a platform device only the valid central executor the hub routed it to
    (`central.is_executor`, never the runner device the session runs on - the shape of `vault.store.session`); for a
    session on a device of an organization that device itself, when nothing was routed (ADR-538 section 6, D-538-1)."""
    row = connection.execute(OPEN_FIND, (operation,)).fetchone()
    if row is None:
        return None
    wg, session_device, executor = cast(UUID, row[0]), cast(UUID, row[1]), row[2]
    if central.is_platform_device(connection, session_device):
        allowed = executor == device and central.is_executor(connection, device, root_key)
    else:
        allowed = executor is None and session_device == device
    return wg if allowed else None


def device_use_allowed(
    connection: Connection, record_id: UUID, owner: UUID, device: UUID, *, operation: UUID, root_key: bytes
) -> bool:
    """`POST /v1/device/mailboxes/{id}/use` and `PUT /v1/device/mailboxes/{id}` (ADR-904 stage S2c, rule E-76): the hub
    decides whether the device may use the mailbox's provider sign-in for the operation - before the token request -
    and store the next version of the record after the provider rotated its refresh token. Allowed only when the record
    is a mailbox of `owner`, the operation is an open `mail.find` (accepted or executing) that this device executes by
    rule E-62 (`_executes`), the record's release mirror names the operation's workgroup and the device is eligible for
    the owner's `CK`. The hub cannot see which mailbox the operation names (its parameters are sealed), so during an
    open `mail.find` the executing device may use any mailbox released to that workgroup - exactly the records it is
    answered and can open for that workgroup anyway (`released_to`). The record's epoch and version of a write are
    checked by `records.put_identity`."""
    found = load_identity(connection, record_id, MAILBOX)
    if found is None or found.owner.id != owner:
        return False
    wg = _executes(connection, operation, device, root_key)
    if wg is None:
        return False
    use = connection.execute(
        "SELECT 1 FROM hub.mailbox_use WHERE credential_id = %s AND wgs ? %s", (record_id, str(wg))
    ).fetchone()
    return use is not None and is_eligible(connection, device, owner)


def released_to(connection: Connection, device: UUID, wg: UUID) -> list[dict[str, Any]]:
    """The records released to the workgroup that the device can open (module docstring)."""
    found = []
    for row in connection.execute(RELEASED, (str(wg),)).fetchall():
        identity = identity_of(row)
        if not is_eligible(connection, device, identity.owner.id):
            continue
        found.append({"id": str(identity.id), **answer(identity)})
        if len(found) == MAX_RELEASED:
            break
    return found
