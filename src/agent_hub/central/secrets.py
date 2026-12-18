"""The operator's central secrets at the hub (rule E-62, ADR-538 sections 1, 2 and 5, step P3; 03-api.md section
4.16a; the format: `agent_hub.central.secretformat`, 04-crypto.md section 4.15e).

The hub stores ciphertext the operator sealed to the device keys of the central executors and opens nothing:

- **Store** (`store`, `POST /v1/platform/central-secrets`, root): every item must carry the root's signature and name a
  recipient that is a valid central executor now (`not_central` otherwise; a runner device never receives one). A
  version below the newest stored version of the same secret is refused (`stale`); the same bytes again change nothing
  (`kept`); another item for a stored version and recipient is refused (`conflict`). Rows are appended and never
  changed or deleted (E-66); the newest version of a secret counts.
- **One recipient** (the DFX credential policy, "Two classes of secrets"): a version of a kind of the image builds
  (`secretformat.BUILD_KINDS`: `registry_token`, `github_app`, `image_signing`, renewable values) is sealed to exactly
  one central executor. Items of one request that name such a version for several devices, and an item whose version
  is stored for another device already, are refused (`build_secret_recipients`), so the hub never holds a second copy.
- **Listing for the operator** (`listing`, `GET /v1/platform/central-secrets`, root): the newest version of every
  secret with its kind, name and recipients - metadata only, so the operator CLI renews a secret under its ID.
- **For a central executor** (`for_device`, `GET /v1/device/central-secrets`): the items of the newest version of every
  secret sealed to the asking device, only while it is a valid central executor that announced `central.secrets`;
  any other device gets none.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit import recorder
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.central import secretformat, store
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError

Connection = psycopg.Connection[Any]
FEATURE = "central.secrets"
STORED, KEPT, NOT_CENTRAL, STALE, CONFLICT = "stored", "kept", "not_central", "stale", "conflict"
RECIPIENTS = secretformat.RECIPIENTS
"""The result of an item of a build kind whose version has, or would have, another recipient as well (module
docstring, **One recipient**)."""
OTHER_RECIPIENT = "SELECT 1 FROM hub.central_secret WHERE id = %s AND version = %s AND device_id <> %s LIMIT 1"

INSERT = (
    "INSERT INTO hub.central_secret (id, version, device_id, kind, name, created_at, sealed, sig, stored_at)"
    " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)"
)
NEWEST = "SELECT max(version) FROM hub.central_secret WHERE id = %s"
ROW = "SELECT sealed, sig, kind, name FROM hub.central_secret WHERE id = %s AND version = %s AND device_id = %s"
LISTING = (
    "SELECT s.id, s.kind, s.name, s.version, array_agg(s.device_id::text ORDER BY s.device_id::text)"
    " FROM hub.central_secret s JOIN (SELECT id, max(version) AS version FROM hub.central_secret GROUP BY id) n"
    " ON n.id = s.id AND n.version = s.version GROUP BY s.id, s.kind, s.name, s.version ORDER BY s.kind, s.name, s.id"
)
FOR_DEVICE = (
    "SELECT s.id, s.version, s.kind, s.name, s.created_at, s.sealed, s.sig FROM hub.central_secret s"
    " JOIN (SELECT id, max(version) AS version FROM hub.central_secret GROUP BY id) n"
    " ON n.id = s.id AND n.version = s.version WHERE s.device_id = %s ORDER BY s.kind, s.name, s.id"
)


def _time(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


def _one(connection: Connection, root_key: bytes, item: Mapping[str, Any], executors: set[str], now: datetime) -> str:
    try:
        checked = secretformat.verify(root_key, item)
    except CryptoError:
        raise HubError("params_invalid") from None
    if checked["device"] not in executors:
        return NOT_CENTRAL
    if (
        checked["kind"] in secretformat.BUILD_KINDS
        and connection.execute(OTHER_RECIPIENT, (checked["id"], checked["version"], checked["device"])).fetchone()
        is not None
    ):
        return RECIPIENTS
    row = connection.execute(NEWEST, (checked["id"],)).fetchone()
    newest = None if row is None else row[0]
    if newest is not None and checked["version"] < newest:
        return STALE
    sealed, sig = b64u_decode(checked["sealed"]), b64u_decode(checked["sig"])
    found = connection.execute(ROW, (checked["id"], checked["version"], checked["device"])).fetchone()
    if found is not None:
        same = (bytes(found[0]), bytes(found[1]), found[2], found[3]) == (sealed, sig, checked["kind"], checked["name"])
        return KEPT if same else CONFLICT
    connection.execute(
        INSERT,
        (
            checked["id"],
            checked["version"],
            checked["device"],
            checked["kind"],
            checked["name"],
            datetime.fromisoformat(checked["created_at"].replace("Z", "+00:00")),
            sealed,
            sig,
            now,
        ),
    )
    return STORED


def store_items(
    connection: Connection, root_key: bytes, items: Iterable[Mapping[str, Any]], now: datetime
) -> dict[str, Any]:
    """Store the operator's items (module docstring): `{results: [{id, device, version, result}]}`."""
    executors = {str(device) for device in store.executors(connection, root_key)}
    found = list(items)
    devices: dict[tuple[object, object], set[object]] = {}
    for item in found:
        if item.get("kind") in secretformat.BUILD_KINDS:
            devices.setdefault((item.get("id"), item.get("version")), set()).add(item.get("device"))
    results = []
    for item in found:
        several = len(devices.get((item.get("id"), item.get("version")), set())) > 1
        result = RECIPIENTS if several else _one(connection, root_key, item, executors, now)
        results.append({"id": item["id"], "device": item["device"], "version": item["version"], "result": result})
    counts = {name: sum(1 for entry in results if entry["result"] == name) for name in (STORED, KEPT)}
    if counts[STORED] == 0:
        recorder.unchanged()
    else:
        detail = {"stored": counts[STORED], "kept": counts[KEPT], "refused": len(results) - sum(counts.values())}
        append_audit(
            connection, AuditRow(at=now, actor_kind="operator", action="central_secret.put", result="ok", detail=detail)
        )
    return {"results": results}


def listing(connection: Connection) -> dict[str, Any]:
    """The newest version of every secret, metadata only (module docstring)."""
    rows = connection.execute(LISTING).fetchall()
    return {
        "secrets": [
            {"id": str(row[0]), "kind": row[1], "name": row[2], "version": int(row[3]), "devices": list(row[4])}
            for row in rows
        ]
    }


def for_device(connection: Connection, device: UUID, root_key: bytes) -> dict[str, Any]:
    """The items sealed to `device` (module docstring)."""
    if not store.is_executor(connection, device, root_key) or not store._announced(connection, [device], FEATURE):
        return {"secrets": []}
    rows = connection.execute(FOR_DEVICE, (device,)).fetchall()
    return {
        "secrets": [
            {
                "id": str(row[0]),
                "version": int(row[1]),
                "kind": row[2],
                "name": row[3],
                "created_at": _time(cast(datetime, row[4])),
                "device": str(device),
                "sealed": b64u_encode(bytes(row[5])),
                "sig": b64u_encode(bytes(row[6])),
            }
            for row in rows
        ]
    }
