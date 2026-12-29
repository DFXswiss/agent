"""Model-access records that only the central executor opens (ADR-1027; ADR-538 sections 1 to 4, rule E-62).

The kinds `google_api_key` and `google_subscription` (`WRITE_KINDS`) are owner decision 1 of 2026-12-12: these keys
and logins never go through a runner device - the runner never opens, checks, stores or provisions them, with no
exception. They are therefore no records of `hub.credential` (sealed under the owner's `CK`, which every eligible
device and every platform device holds) but rows of `hub.central_credential`, sealed to the device key of every valid
central executor (`agent_hub.crypto.central_credential`, "sealed to the central executor" of ADR-538 section 1 before
step P5).

**The second program's kinds** (`MOVED_KINDS`: `openai_api_key`, `openai_subscription`). The owner decision of
2026-12-14 (recorded in ADR-1027 and ADR-538) handles the second agent program's credentials exactly like the first
program's: they are records of `hub.credential` under the owner's `CK` (`agent_hub.credentials.records`), read by the
same devices as `anthropic_api_key` and `claude_subscription`. A row of these kinds written here before is kept (E-66):
it is still listed (`list_meta`), removable (`remove`) and readable by a central executor it is sealed to
(`for_executor`), but no new version is taken (`put`: `404 not_found`, as for a kind this store does not know) and it
counts for no access (`has_usable`).

**Recipients.** A write is taken only when the record is sealed to exactly the devices named in a valid central
certificate now (`agent_hub.central.store.executors`, which never names a runner device): without one the write is
`409 conflict` with reason `central_unavailable` - nothing is stored that a runner could open, and there is no other
key path. A record sealed to another set is `409 conflict` with reason `recipients_stale` (the client reads the
executors again and seals anew). `executor_keys` gives the client the devices with their certificates and key IDs to
seal to; the client checks them itself against the verified platform log (zero trust).

**Writes** (`put`) take only `WRITE_KINDS` and refuse the subscription kind until the owner decides (`OPEN_KINDS`:
`409 combination_unavailable`
with the reason `owner_decision_open`, ADR-1027 section 12), then check, in this order: the record form and the
author's signature (the owner's identity or the owner's own-identity agent for a browser write; a valid central
executor answering the owner's active `model.login`
for a login's result, `agent_hub.requests.store.authorizes_write`), the header naming the owner, kind and author, the
recipients, `version = expected_version + 1`, and under a lock of the owner the stored version (`409
version_conflict` with `expected`); a repeat of the stored bytes answers the stored version. One live record per owner
and kind; an update keeps its ID.

**Removal** (`remove`) never deletes (E-66): the live row gets `removed_at` and is no longer served, listed or counted;
a later write of the kind starts a new record (version 1, a new ID).

**Readers.** The owner's client lists the metadata (`list_meta`: ID, kind, version, times, the devices it is sealed to,
whether it is usable now). Only a valid central executor that is a recipient reads the sealed record
(`for_executor`); every other device - every runner device - gets `403 forbidden` and is never noticed of a change:
no row of `hub.credential_notice` and no `credentials` hint names these kinds.

**Usable** (`has_usable`): the owner has a live record of a kind of `WRITE_KINDS` that is sealed to at least one valid
central executor now. The access order of the hub (ADR-1027, family `google`, route `relay`) asks this before it names
the relay; without it the order fails with `combination_unavailable` detail `credential`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents import combinations
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.central import store as central
from agent_hub.credentials.records import Author, lock_owner
from agent_hub.crypto import central_credential as fmt
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical, format_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import ERROR_STATUSES, HubError

Connection = psycopg.Connection[Any]
KINDS = fmt.KINDS
"""Every kind a row of `hub.central_credential` may have (listed, removed and read by a central executor)."""
MOVED_KINDS = frozenset({fmt.OPENAI_API_KEY, fmt.OPENAI_SUBSCRIPTION})
"""The second agent program's kinds, records under the owner's `CK` since the owner decision of 2026-12-14 (module
docstring): their rows here are kept, never written again, and count for no access."""
WRITE_KINDS = KINDS - MOVED_KINDS
"""The kinds this store takes a new version of: the family `google`."""
RELAY_KINDS = frozenset({fmt.GOOGLE_API_KEY})
"""The kinds the central model relay injects for a session (ADR-538 section 3, ADR-1027): only the API key. A
subscription login of the family `google` is stored and logged in centrally, but it cannot carry a session through
the relay without its token reaching the session's VM (the agent program sends its own login from the VM, or talks to
the provider directly) - an open point of the owner. Until it is decided a session with access kind `subscription` of
this family fails with `combination_unavailable` detail `relay` (`relay_serves`); the token never goes into a VM or
onto a runner device."""
OPEN_KINDS = WRITE_KINDS - RELAY_KINDS
"""The subscription login of the relayed family: no record of it is taken until the owner decides (ADR-1027 section 12
b and c; `409 combination_unavailable` with the reason `owner_decision_open`, `put`)."""
CENTRAL_UNAVAILABLE = "central_unavailable"
RECIPIENTS_STALE = "recipients_stale"
_LIVE = "removed_at IS NULL"
_COLUMNS = "id, version, header_text, ct, sig, recipients, created_at, updated_at"


@dataclass(frozen=True)
class Stored:
    """A live record."""

    id: UUID
    version: int
    header_text: str
    ct: bytes
    sig: bytes
    recipients: tuple[UUID, ...]
    created_at: datetime
    updated_at: datetime

    def record(self) -> dict[str, Any]:
        """The API form `{header, ct, sig}`."""
        return {"header": json.loads(self.header_text), "ct": b64u_encode(self.ct), "sig": b64u_encode(self.sig)}


def _stored(connection: Connection, owner: UUID, kind: str, *, lock: bool = False) -> Stored | None:
    suffix = " FOR UPDATE" if lock else ""
    row = connection.execute(
        f"SELECT {_COLUMNS} FROM hub.central_credential WHERE owner_id = %s AND kind = %s AND {_LIVE}{suffix}",
        (owner, kind),
    ).fetchone()
    if row is None:
        return None
    return Stored(row[0], row[1], row[2], bytes(row[3]), bytes(row[4]), _devices(row[5]), row[6], row[7])


def _devices(texts: list[str]) -> tuple[UUID, ...]:
    """The recipients of a stored row (kept as text, the form of every array of the export)."""
    return tuple(UUID(text) for text in texts)


def executor_keys(connection: Connection, root_key: bytes) -> list[dict[str, Any]]:
    """The valid central executors a record is sealed to, by device: the device, its X25519 key and its central
    certificate (`GET /v1/me/model-credentials` `executors`); empty while no central executor exists."""
    valid = {
        UUID(cast(dict[str, str], cert["cert"])["device"]): cert
        for cert in central.valid_certificates(connection, root_key)
    }
    if not valid:
        return []
    rows = connection.execute(
        "SELECT id, kem_pub FROM hub.device WHERE id = ANY(%s::uuid[]) AND state = 'active' ORDER BY id",
        (sorted(valid),),
    ).fetchall()
    return [{"device": str(row[0]), "kem": b64u_encode(bytes(row[1])), "certificate": valid[row[0]]} for row in rows]


def _recipients(connection: Connection, header: Mapping[str, object], root_key: bytes) -> tuple[UUID, ...]:
    """The record's recipients, exactly the valid central executors now (module docstring, `Recipients`)."""
    executors = sorted(UUID(item["device"]) for item in executor_keys(connection, root_key))
    if not executors:
        raise HubError("conflict", detail={"reason": CENTRAL_UNAVAILABLE})
    named = [UUID(device) for device in fmt.recipients(dict(header))]
    if named != executors:
        raise HubError("conflict", detail={"reason": RECIPIENTS_STALE})
    return tuple(named)


def _verify(record: object, *, owner: UUID, kind: str, author: Author) -> dict[str, object]:
    try:
        header = fmt.verify(record, author.sig_public)
    except CryptoError as error:
        raise HubError(error.code if error.code in ERROR_STATUSES else "request_invalid") from None
    if header["owner"] != str(owner) or header["kind"] != kind or header["author"] != str(author.id):
        raise HubError("header_invalid")
    return header


def _audit(
    connection: Connection, action: str, actor: Author, *, now: datetime, record_id: UUID, detail: dict[str, Any]
) -> None:
    actor_kind, actor_id = actor.actor
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind=actor_kind,
            actor_id=actor_id,
            action=action,
            result="ok",
            device_id=actor.device_id,
            target_kind="central_credential",
            target_id=str(record_id),
            detail=detail,
        ),
    )


def put(
    connection: Connection,
    *,
    owner: UUID,
    kind: str,
    record: Mapping[str, Any],
    expected_version: int,
    author: Author,
    now: datetime,
    root_key: bytes,
) -> int:
    """Store a new version of the owner's record of `kind` (module docstring, `Writes`); the version now stored. A kind
    of `MOVED_KINDS` is `404 not_found`: its records live under the owner's `CK` (`PUT /v1/me/credentials/{kind}`)."""
    if kind not in WRITE_KINDS:
        raise HubError("not_found")
    if kind in OPEN_KINDS:
        raise combinations.unavailable(combinations.OWNER_DECISION_OPEN)
    header = _verify(record, owner=owner, kind=kind, author=author)
    if header["version"] != expected_version + 1:
        raise HubError("request_invalid", detail={"pointers": ["/record/header/version"]})
    lock_owner(connection, owner)
    recipients = _recipients(connection, header, root_key)
    content = (canonical(dict(header)).decode("ascii"), b64u_decode(record["ct"]), b64u_decode(record["sig"]))
    stored = _stored(connection, owner, kind, lock=True)
    if stored is not None and (stored.header_text, stored.ct, stored.sig) == content:
        unchanged()
        return stored.version
    record_id = UUID(cast(str, header["id"]))
    if stored is not None and stored.id != record_id:
        # before the version: a client repeats a `version_conflict`, which would replace a record it never read
        raise HubError("request_invalid", detail={"pointers": ["/record/header/id"]})
    current = 0 if stored is None else stored.version
    if expected_version != current:
        raise HubError("version_conflict", detail={"expected": current})
    if stored is None:
        taken = connection.execute("SELECT 1 FROM hub.central_credential WHERE id = %s", (record_id,)).fetchone()
        if taken is not None:
            raise HubError("id_conflict")
        connection.execute(
            "INSERT INTO hub.central_credential (id, owner_id, kind, version, header_text, ct, sig, recipients,"
            " created_at, updated_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
            (record_id, owner, kind, header["version"], *content, [str(item) for item in recipients], now, now),
        )
    else:
        connection.execute(
            "UPDATE hub.central_credential SET version = %s, header_text = %s, ct = %s, sig = %s, recipients = %s,"
            " updated_at = %s WHERE id = %s",
            (header["version"], *content, [str(item) for item in recipients], now, record_id),
        )
    version = expected_version + 1  # the header's version (checked above)
    detail = {"kind": kind, "version": version}
    _audit(connection, "central_credential.put", author, now=now, record_id=record_id, detail=detail)
    return version


def remove(connection: Connection, *, owner: Author, kind: str, now: datetime) -> int:
    """Hide the owner's live record of `kind` (`removed_at`, E-66; `404 not_found` without one); its version."""
    if kind not in KINDS:
        raise HubError("not_found")
    lock_owner(connection, owner.id)
    row = connection.execute(
        f"UPDATE hub.central_credential SET removed_at = %s WHERE owner_id = %s AND kind = %s AND {_LIVE}"
        " RETURNING id, version",
        (now, owner.id, kind),
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    detail = {"kind": kind, "version": row[1]}
    _audit(connection, "central_credential.remove", owner, now=now, record_id=row[0], detail=detail)
    return cast(int, row[1])


def _usable(recipients: tuple[UUID, ...], valid: set[UUID]) -> bool:
    return bool(valid.intersection(recipients))


def list_meta(connection: Connection, owner: UUID, root_key: bytes) -> list[dict[str, Any]]:
    """The metadata of the owner's live records, by kind (module docstring, `Readers`)."""
    rows = connection.execute(
        f"SELECT id, kind, version, recipients, created_at, updated_at FROM hub.central_credential"
        f" WHERE owner_id = %s AND {_LIVE} ORDER BY kind",
        (owner,),
    ).fetchall()
    valid = set(central.executors(connection, root_key)) if rows else set()
    return [
        {
            "id": str(record_id),
            "kind": kind,
            "version": version,
            "recipients": list(recipients),
            "usable": _usable(_devices(recipients), valid),
            "created_at": format_time(created_at),
            "updated_at": format_time(updated_at),
        }
        for record_id, kind, version, recipients, created_at, updated_at in rows
    ]


def relay_serves(kind: str) -> bool:
    """The central model relay can carry a session on the owner's record of `kind` (`RELAY_KINDS`): the access order
    names `relay` for the API key of `google` only; for its subscription kind it fails with `combination_unavailable`
    detail `relay` until the owner decides how such a login reaches the provider without its token entering the VM
    (ADR-1027)."""
    return kind in RELAY_KINDS


def has_usable(connection: Connection, owner: UUID, kind: str, root_key: bytes) -> bool:
    """The owner has a live record of `kind` sealed to at least one valid central executor now (module docstring,
    `Usable`): the question of the access order for the family `google` (ADR-1027). A row of `MOVED_KINDS` counts for
    nothing: the second program's access is the organization's record under its credential key, else the owner's
    record under `CK` (`agent_hub.models.access`, ADR-1882 as amended on 2026-12-21)."""
    if kind not in WRITE_KINDS:
        return False
    stored = _stored(connection, owner, kind)
    return stored is not None and _usable(stored.recipients, set(central.executors(connection, root_key)))


def for_executor(connection: Connection, device: UUID, owner: UUID, kind: str, root_key: bytes) -> dict[str, Any]:
    """The owner's sealed record of `kind` for a central executor (`GET /v1/device/model-credentials/{owner}/{kind}`):
    `403 forbidden` for every device that is not a valid central executor - every runner device -, `404 not_found`
    without a live record or when the record is not sealed to the device. The central model relay reads the record
    of a session grant's pinned kind through this (ADR-538 section 3, ADR-1027)."""
    if not central.is_executor(connection, device, root_key):
        raise HubError("forbidden")
    stored = _stored(connection, owner, kind) if kind in KINDS else None
    if stored is None or device not in stored.recipients:
        raise HubError("not_found")
    return stored.record()
