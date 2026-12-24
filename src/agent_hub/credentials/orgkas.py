"""The organization's KAS login (ADR-418 and ADR-1892 as amended on 2026-12-23), on while both switches `org_kas`
and `org_subscriptions` are on (`routes.org_kas_on`).

The owner decision of 2026-12-23: the KAS login of the mail provider is a login of the company, not of a person, and
an active admin of an organization has access to everything of the organization without a grant per person. So an
organization owns at most one `kas` record (`owner_kind = org`, its primary record of the kind; migration
`20261224120548_org_kas`), sealed under the organization's credential key, whose readers are the organization's
devices, its active admins and their agents (ADR-1892, KM-35 as amended). Every active admin has the owner's rights on
it and no admin more than another; a member that is no admin, a former admin, an admin of another organization and an
unknown or malformed organization get `404 not_found`, the rule of ADR-1892 (`rights.require` with `rights.ORG_ADMIN`).

- `stored(connection, owner, owner_kind)`: the owner's `kas` record (the organization's, or a user's from before).
- `put(...)`: an active admin stores or replaces the organization's record, sealed under the organization's current
  epoch and signed by the caller (the admin's identity or its own-identity agent, `credentials.routes.user_author`):
  the checks of `records.put_record` (form and signature, header owner, kind and author, `epoch_stale`, version =
  `expected_version` + 1, `409 version_conflict` with `detail.expected`, an idempotent repeat of the stored bytes, an
  update keeps the record ID). An organization without a credential key yet gets one from an admin's rotation first
  (`POST /v1/orgs/{org}/credentials/rotate` with no record), as for its subscriptions.
- `delete(...)`: an active admin removes it, named by the ID and version its client showed (the query of `DELETE
  /v1/orgs/{org}/kas`): another record or version is `409 version_conflict` with `detail.expected`, nothing deleted
  or audited (`404 not_found` without one). The hub never reads the reservation of a takeover inside the sealed body;
  the clients refuse to delete a record a takeover holds while it opens on them, and delete one that does not open by
  its header (the run that held it stops with `takeover_lost`).
- `reveal(...)`: an active admin's client reports that it shows the password to the person (the client opens the
  record itself; the hub never sees the value). The hub writes the audit row `credential.reveal` without the value; the
  client shows the password only after this answered. The ID and version of the opened record must be the stored
  ones (`409 version_conflict`, nothing audited). The route admits only the person's own identity (`human_only`).
- `move(...)`: the owner of a user's `kas` record from before moves it to an organization it is an active admin of, in
  one statement: the same row, the same ID, its owner, version and sealed content changed together, so the user's
  record disappears exactly when the organization's is stored. The record comes sealed again by the caller's client
  under the organization's current epoch (the same body, opened with the caller's `CK`; no password is typed again),
  with the version of the user's record + 1; `expected_version` is the user's stored version. An organization that
  holds a `kas` record already is `409 conflict` with reason `exists` (nothing changes: the user's record stays, its
  owner may delete it). A repeat of a finished move is answered with the stored version.

Never to a session (the owner decision of 2026-12-23): no agent paired to a platform session - the hosted
orchestrator's agent or an agent of a session (`agents.scope.session_paired`) - gets or changes the record. The key
cannot enforce it, because an admin's agent is a reader of the organization's key; the hub's routes do (`admit`): every
route of `/v1/orgs/{org}/kas` answers such a caller after the 404 rule `403 forbidden` with reason `human_only`,
`GET /v1/orgs/{org}/subscriptions` leaves the `kas` item out of its `program_records`, and its rotation of the
organization's key (`orgowned.rotate_org` with `session`) is `403 forbidden` `human_only` while the organization holds
its `kas` record (a rotation must carry every record, so it could not leave the record out). The reveal route admits
only the person's own identity.

No device reads the organization's record: the device routes serve an organization only its records of
`records.ORG_PRIMARY_KINDS` (`agent_hub.credentials.routes.get_device_credential`), so a write of it notes no change
for a device. The move notes the change of the user's record for the devices that hold the user's `CK`, as a delete
does. Every write appends `credential.put` / `credential.delete` with `owner_kind` (and `org_id` for the
organization's record); a move appends both, the delete of the user's record and the put of the organization's. The
organization's key rotation seals it again with every other record of the organization (`orgowned.rotate_org`), and
`GET /v1/orgs/{org}/subscriptions` lists it among `program_records` for that rotation.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg
import psycopg.errors

from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.credentials import notices, records
from agent_hub.crypto.encoding import b64u_decode, canonical, format_time
from agent_hub.errors import HubError
from agent_hub.orgs import rights
from agent_hub.wraps.rules import cred_epoch

Connection = psycopg.Connection[Any]
KIND = records.KAS
_STORED = (
    f"SELECT {records.IDENTITY_COLUMNS} FROM hub.credential WHERE owner_id = %s AND kind = %s AND owner_kind = %s"
    " AND is_primary"
)
"""The owner's one `kas` record: a probe of the unique index `credential_owner_primary`."""
_HELD = "SELECT 1 FROM hub.credential WHERE owner_id = %s AND kind = %s AND owner_kind = 'org' AND is_primary"
"""Whether the organization holds its `kas` record: the same probe without the record's columns."""
_MOVE = (
    "UPDATE hub.credential SET owner_id = %s, owner_kind = 'org', version = %s, epoch = %s, header_text = %s, ct = %s,"
    " sig = %s, updated_at = %s WHERE id = %s AND owner_kind = 'user'"
)
"""The move of a user's record to the organization: one statement over the primary key."""


def stored(
    connection: Connection, owner: UUID, owner_kind: str = records.ORG, *, lock: bool = False
) -> records.Identity | None:
    """The owner's `kas` record (module docstring), None without one."""
    suffix = " FOR UPDATE" if lock else ""
    row = connection.execute(_STORED + suffix, (owner, KIND, owner_kind)).fetchone()
    return None if row is None else records.identity_of(row)


def answer(identity: records.Identity) -> dict[str, Any]:
    """The body of `GET /v1/orgs/{org}/kas`: the sealed record and the time of its last change."""
    return {
        "record": records.record_json(identity.header_text, identity.ct, identity.sig),
        "updated_at": format_time(identity.updated_at),
    }


def listed(connection: Connection, org: UUID) -> list[dict[str, Any]]:
    """The organization's `kas` record as `GET /v1/orgs/{org}/subscriptions` lists it after the second program's
    records: `{kind, record}` with the sealed record, none without one. It is listed whatever the switches
    `org_kas` and `org_subscriptions` say: a client from before ADR-418 as amended seals it again like the program's
    records, by its header, so its rotation stays complete."""
    found = stored(connection, org)
    if found is None:
        return []
    return [{"kind": KIND, "record": records.record_json(found.header_text, found.ct, found.sig)}]


def admit(connection: Connection, *, org: UUID, user: UUID, session: bool) -> None:
    """The caller may use the organization's KAS login (module docstring, "Never to a session"): the 404 rule of
    ADR-1892 first (`rights.require` with `rights.ORG_ADMIN`), then an agent paired to a platform session (`session`,
    `agents.scope.session_paired`) is `403 forbidden` with reason `human_only`."""
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org)
    if session:
        raise HubError("forbidden", detail={"reason": "human_only"})


def _locked_admin(connection: Connection, org: UUID, user: UUID) -> None:
    """The organization's lock (`records.lock_owner`), then the admin right again under it: a demotion in the
    organization's log holds the same row (`orgs.append`), so one that committed while this write waited is seen here
    and refused with the `404` of the rule, as `orgowned._rotate_org` does."""
    records.lock_owner(connection, org, records.ORG)
    rights.require(connection, user, rights.ORG_ADMIN, org_id=org)


def held(connection: Connection, org: UUID) -> bool:
    """Whether the organization holds its `kas` record (one probe of `credential_owner_primary`)."""
    return connection.execute(_HELD, (org, KIND)).fetchone() is not None


SNAPSHOT = "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ"
"""The first statement of a read of the KAS login: the admin right and the record come from one snapshot, as
`orgs.routes.log_page` and `costs.routes` read theirs."""


def read(connection: Connection, *, org: UUID, user: UUID, session: bool = False) -> records.Identity:
    """The organization's record for an active admin, `404 not_found` otherwise and without one; `403 forbidden`
    `human_only` for an admin's agent paired to a session (`admit`). Called first in its transaction: it sets the
    transaction to `REPEATABLE READ` (`SNAPSHOT`), so the right and the record are one snapshot - a record stored after
    the caller's demotion committed is never served on a right read before it. No statement of it takes a row lock
    (`stored` without `lock`), so an append to the organization's log after the snapshot began never fails it."""
    connection.execute(SNAPSHOT)
    admit(connection, org=org, user=user, session=session)
    found = stored(connection, org)
    if found is None:
        raise HubError("not_found")
    return found


def _content(
    record: Mapping[str, Any], header: Mapping[str, object], expected_version: int
) -> tuple[str, bytes, bytes]:
    """The stored form `(header_text, ct, sig)` of a checked record whose version is `expected_version` + 1."""
    if header["version"] != expected_version + 1:
        raise HubError("request_invalid", detail={"pointers": ["/record/header/version"]})
    return canonical(dict(header)).decode("ascii"), b64u_decode(record["ct"]), b64u_decode(record["sig"])


def _checked(connection: Connection, org: UUID, record: Mapping[str, Any], author: records.Author) -> dict[str, object]:
    """Steps 1 to 3 of `records`: the record is the organization's `kas` record, written by `author` under the
    organization's current epoch."""
    return records.verify_record(record, owner=org, kind=KIND, author=author, epoch=cred_epoch(connection, str(org)))


def _audit(
    connection: Connection,
    action: str,
    author: records.Author,
    now: datetime,
    *,
    record_id: UUID,
    version: int,
    owner_kind: str,
    org: UUID | None,
) -> None:
    actor_kind, actor_id = author.actor
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind=actor_kind,
            actor_id=actor_id,
            action=action,
            result="ok",
            org_id=org,
            target_kind="credential",
            target_id=str(record_id),
            detail={"kind": KIND, "version": version, "owner_kind": owner_kind},
        ),
    )


def put(
    connection: Connection,
    *,
    org: UUID,
    user: UUID,
    author: records.Author,
    record: Mapping[str, Any],
    expected_version: int,
    now: datetime,
    session: bool = False,
) -> records.Change:
    """Store a version of the organization's record (module docstring)."""
    admit(connection, org=org, user=user, session=session)
    _locked_admin(connection, org, user)
    header = _checked(connection, org, record, author)
    content = _content(record, header, expected_version)
    found = stored(connection, org, lock=True)
    if found is not None and (found.header_text, found.ct, found.sig) == content:
        unchanged()  # an idempotent repeat writes nothing
        return records.Change(version=found.version, devices=(), stored=False)
    current = 0 if found is None else found.version
    if expected_version != current:
        raise HubError("version_conflict", detail={"expected": current})
    version = cast(int, header["version"])
    if found is None:
        record_id = UUID(cast(str, header["id"]))
        try:
            with connection.transaction():
                connection.execute(
                    "INSERT INTO hub.credential (id, owner_id, kind, version, epoch, header_text, ct, sig, updated_at,"
                    " owner_kind, created_at, is_primary) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'org', %s, true)",
                    (record_id, org, KIND, version, header["epoch"], *content, now, now),
                )
        except psycopg.errors.UniqueViolation:
            raise HubError("id_conflict") from None
    elif str(found.id) != header["id"]:
        raise HubError("request_invalid", detail={"pointers": ["/record/header/id"]})
    else:
        record_id = found.id
        connection.execute(
            "UPDATE hub.credential SET version = %s, epoch = %s, header_text = %s, ct = %s, sig = %s, updated_at = %s"
            " WHERE id = %s",
            (version, header["epoch"], *content, now, record_id),
        )
    _audit(connection, "credential.put", author, now, record_id=record_id, version=version, owner_kind="org", org=org)
    return records.Change(version=version, devices=())


def delete(
    connection: Connection,
    *,
    org: UUID,
    user: UUID,
    actor: records.Author,
    record_id: UUID,
    version: int,
    now: datetime,
    session: bool = False,
) -> records.Change:
    """Remove the organization's record `record_id` of `version`, the one the admin's client showed (module
    docstring): compared with the stored record under the organization's lock, so another record or version - stored,
    replaced or deleted and stored anew meanwhile - is `409 version_conflict` with the stored version, and nothing is
    deleted or audited."""
    admit(connection, org=org, user=user, session=session)
    _locked_admin(connection, org, user)
    found = stored(connection, org, lock=True)
    if found is None:
        raise HubError("not_found")
    if record_id != found.id or version != found.version:
        raise HubError("version_conflict", detail={"expected": found.version})
    connection.execute("DELETE FROM hub.credential WHERE id = %s", (found.id,))
    _audit(connection, "credential.delete", actor, now, record_id=found.id, version=version, owner_kind="org", org=org)
    return records.Change(version=version, devices=())


def reveal(
    connection: Connection,
    *,
    org: UUID,
    user: UUID,
    actor: records.Author,
    record_id: UUID,
    version: int,
    now: datetime,
) -> None:
    """Record that an active admin's client shows the password of the stored record `record_id` of `version` (module
    docstring). The route checked the admin right and the person (`routes.reveal_org_kas`); the right is read again
    under the organization's lock (`_locked_admin`), so a demotion that commits meanwhile refuses it. Another record or
    version - the record was replaced, or deleted and stored anew, after the client opened it - is `409
    version_conflict` with the stored version, and nothing is audited."""
    _locked_admin(connection, org, user)
    found = stored(connection, org)
    if found is None:
        raise HubError("not_found")
    if record_id != found.id or version != found.version:
        raise HubError("version_conflict", detail={"expected": found.version})
    _audit(connection, "credential.reveal", actor, now, record_id=found.id, version=version, owner_kind="org", org=org)


def move(
    connection: Connection,
    *,
    org: UUID,
    user: UUID,
    author: records.Author,
    record: Mapping[str, Any],
    expected_version: int,
    now: datetime,
    root_key: bytes,
    session: bool = False,
) -> records.Change:
    """Move the caller's own `kas` record to the organization in one statement (module docstring)."""
    admit(connection, org=org, user=user, session=session)
    # the order of the transfer of subscriptions (`orgowned.put_item`): the former owner first, then the new one
    records.lock_owner(connection, user, records.USER)
    _locked_admin(connection, org, user)
    header = _checked(connection, org, record, author)
    own = stored(connection, user, records.USER, lock=True)
    held = stored(connection, org, lock=True)
    if own is None:
        sent = (canonical(dict(header)).decode("ascii"), b64u_decode(record["ct"]), b64u_decode(record["sig"]))
        if held is not None and str(held.id) == header["id"] and (held.header_text, held.ct, held.sig) == sent:
            unchanged()  # the repeat of a finished move
            return records.Change(version=held.version, devices=())
        raise HubError("not_found")
    if expected_version != own.version:
        raise HubError("version_conflict", detail={"expected": own.version})
    if held is not None:
        raise HubError("conflict", detail={"reason": "exists"})
    if str(own.id) != header["id"]:
        raise HubError("request_invalid", detail={"pointers": ["/record/header/id"]})
    content = _content(record, header, expected_version)
    version = cast(int, header["version"])
    connection.execute(_MOVE, (org, version, header["epoch"], *content, now, own.id))
    _audit(
        connection, "credential.delete", author, now, record_id=own.id, version=own.version, owner_kind="user", org=None
    )
    _audit(connection, "credential.put", author, now, record_id=own.id, version=version, owner_kind="org", org=org)
    # the devices that hold the user's `CK` re-read its records, as after a delete
    devices = notices.note_change(connection, user, [KIND], now, root_key=root_key, except_device=author.device_id)
    return records.Change(version=version, devices=tuple(devices))
