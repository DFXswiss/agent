"""The hub's part of the central model relay (rule E-62, ADR-538 sections 3 and 3a, step P3 part 2; 03-api.md section
6.1, contracts/changes/ADR-538-P3-relay.md).

The hub routes and stores; it opens nothing. A grant is ciphertext sealed to a guest's boot key, and the hub keeps it
as it keeps every other sealed item.

- **Boot keys** (`record_key`, outbox item `relay_key` of a runner that announced `model.relay`): the public boot
  key a session's guest named in its newest start or resume answer. Appended to `hub.relay_key`; the newest row of a
  session counts (E-66: nothing is changed or deleted).
- **The list for a central executor** (`listed`, `central.relay.sessions` of `GET /v1/device/state`): for a valid
  central executor that announced `central.relay`, the live sessions on platform devices whose runner announced
  `model.relay` and reported a boot key, each with its current access order (`agent_hub.models.access.orders`), its
  family (`hub.session.bound_family`; an unbound session takes the family of its order's kind,
  `agent_hub.models.access.GATEWAY`), and the newest grant stored for its current key (`grant_id`, null: none).
  Devices of an organization are never listed (D-538-1).
- **Grants** (`store_grants`, `POST /v1/device/relay-grants`): an item is stored only from a valid central executor
  that announced `central.relay`, for a session the hub lists (`not_listed` otherwise) and for the session's current
  boot key (`stale_key` otherwise); appended to `hub.relay_grant`, the newest per session and key counts.
- **The grant for a runner** (`grants_for`, `sessions[].relay`): the newest grant of each of the device's sessions
  sealed to the key the device reported last, only for a runner that announced `model.relay`.
- **Reports of the relay** (`session_served`): `access_observation` and `access_refused` of a central executor that
  announced `central.relay` are taken for the sessions it serves, as the session's own runner's are.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.audit import recorder
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.central import store
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError

Connection = psycopg.Connection[Any]
RELAY = "relay"
FEATURE = "central.relay"
RUNNER_FEATURE = "model.relay"
NOT_CENTRAL, NOT_LISTED, STALE_KEY = "not_central", "not_listed", "stale_key"
ENDED = ("stopped", "failed")
"""A session in any other state is live (the rule of `agent_hub.sessions.device_state`)."""
FAMILY_OF_GATEWAY = {"anthropic": "claude", "openrouter": "openrouter"}
"""The provider family (ADR-791) of a gateway upstream of `agent_hub.models.access.GATEWAY`, for a session the hub has
not bound yet."""
PAGE = 10000
SEALED_RE = re.compile(r"^[A-Za-z0-9_-]{64,4096}$")

KEY_INSERT = "INSERT INTO hub.relay_key (session_id, device_id, boot_key, reported_at) VALUES (%s, %s, %s, %s)"
CURRENT_KEYS = (
    "SELECT DISTINCT ON (session_id) session_id, device_id, boot_key FROM hub.relay_key"
    " WHERE session_id = ANY(%s::uuid[]) ORDER BY session_id, reported_at DESC, id DESC"
)
NEWEST_GRANTS = (
    "SELECT DISTINCT ON (session_id, boot_key) session_id, boot_key, grant_id, sealed FROM hub.relay_grant"
    " WHERE session_id = ANY(%s::uuid[]) ORDER BY session_id, boot_key, created_at DESC, grant_id DESC"
)
GRANT_INSERT = (
    "INSERT INTO hub.relay_grant (grant_id, session_id, executor_id, boot_key, sealed, created_at)"
    " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (grant_id) DO NOTHING"
)
LIVE_SESSIONS = (
    "SELECT s.id, s.device_id, s.org_id, s.owner_id, s.bound_family, s.model_access FROM hub.session s"
    " JOIN hub.device d ON d.id = s.device_id"
    " WHERE s.state <> ALL(%s) AND d.kind = 'platform' AND %s = ANY(d.features) ORDER BY s.id LIMIT %s"
)


def _key(value: bytes) -> str:
    return b64u_encode(value)


def record_key(connection: Connection, device: UUID, session: UUID, boot_key: str, at: datetime) -> None:
    """Keep the boot key a runner reported for a session that runs on it (module docstring)."""
    try:
        raw = b64u_decode(boot_key, 32)
    except CryptoError:
        raise HubError("params_invalid") from None
    connection.execute(KEY_INSERT, (session, device, raw, at))


def serves(connection: Connection, device: UUID, root_key: bytes) -> bool:
    """`device` is a valid central executor that announced `central.relay`."""
    return store.is_executor(connection, device, root_key) and bool(store._announced(connection, [device], FEATURE))


def _current_keys(connection: Connection, sessions: Iterable[UUID]) -> dict[UUID, tuple[UUID, bytes]]:
    wanted = sorted({str(session) for session in sessions})
    rows = connection.execute(CURRENT_KEYS, (wanted,)).fetchall()
    return {cast(UUID, row[0]): (cast(UUID, row[1]), bytes(row[2])) for row in rows}


def _newest_grants(connection: Connection, sessions: Iterable[UUID]) -> dict[tuple[UUID, bytes], tuple[UUID, bytes]]:
    wanted = sorted({str(session) for session in sessions})
    rows = connection.execute(NEWEST_GRANTS, (wanted,)).fetchall()
    return {(cast(UUID, row[0]), bytes(row[1])): (cast(UUID, row[2]), bytes(row[3])) for row in rows}


def _family(bound: str | None, model_access: str | None) -> str | None:
    if bound is not None:
        return bound
    from agent_hub.models import access  # noqa: PLC0415 - the decision imports this area's store

    gateway = None if model_access is None else access.GATEWAY.get(model_access)
    return None if gateway is None else FAMILY_OF_GATEWAY.get(gateway)


def listed(connection: Connection, executor: UUID, root_key: bytes) -> list[dict[str, Any]]:
    """`central.relay.sessions` for `executor` (module docstring); empty for any other device."""
    if not serves(connection, executor, root_key):
        return []
    rows = connection.execute(LIVE_SESSIONS, (list(ENDED), RUNNER_FEATURE, PAGE)).fetchall()
    sessions = {cast(UUID, row[0]): row for row in rows}
    keys = _current_keys(connection, sessions)
    grants = _newest_grants(connection, sessions)
    from agent_hub.models import access  # noqa: PLC0415 - the decision imports this area's store

    found_orders = access.orders(connection, list(keys))
    out = []
    for session, (device, key) in sorted(keys.items()):
        row = sessions[session]
        family = _family(row[4], row[5])
        if device != row[1] or family is None:
            continue  # a key of a former device of the session, or a session without a family yet
        grant = grants.get((session, key))
        out.append(
            {
                "session_id": str(session),
                "device_id": str(device),
                "org_id": str(row[2]),
                "owner_id": str(row[3]),
                "boot_key": _key(key),
                "family": family,
                "access": found_orders.get(str(session)),
                "grant_id": None if grant is None else str(grant[0]),
            }
        )
    return out


def store_grants(
    connection: Connection, executor: UUID, root_key: bytes, items: Iterable[Mapping[str, str]], now: datetime
) -> dict[str, Any]:
    """Store the grants a central executor issued (module docstring); `{stored, refused}`."""
    entries = list(items)
    if not serves(connection, executor, root_key):
        recorder.unchanged()
        return {"stored": [], "refused": [{"grant_id": item["grant_id"], "reason": NOT_CENTRAL} for item in entries]}
    known = {item["session_id"]: item for item in listed(connection, executor, root_key)}
    stored: list[str] = []
    refused: list[dict[str, str]] = []
    for item in entries:
        listing = known.get(item["session_id"])
        if listing is None:
            refused.append({"grant_id": item["grant_id"], "reason": NOT_LISTED})
            continue
        if listing["boot_key"] != item["boot_key"]:
            refused.append({"grant_id": item["grant_id"], "reason": STALE_KEY})
            continue
        sealed = b64u_decode(item["sealed"])
        connection.execute(
            GRANT_INSERT,
            (item["grant_id"], item["session_id"], executor, b64u_decode(item["boot_key"], 32), sealed, now),
        )
        stored.append(item["grant_id"])
    if stored:
        detail = {"stored": len(stored), "refused": len(refused)}
        row = AuditRow(
            at=now, actor_kind="device", action="relay_grant.put", result="ok", device_id=executor, detail=detail
        )
        append_audit(connection, row)
    else:
        recorder.unchanged()
    return {"stored": stored, "refused": refused}


def grants_for(connection: Connection, device: UUID, sessions: Iterable[str]) -> dict[str, dict[str, str]]:
    """`sessions[].relay` of the device's sessions (module docstring); empty for a runner without `model.relay`."""
    if not store._announced(connection, [device], RUNNER_FEATURE):
        return {}
    wanted = [UUID(session) for session in sessions]
    keys = _current_keys(connection, wanted)
    grants = _newest_grants(connection, wanted)
    out: dict[str, dict[str, str]] = {}
    for session, (reporter, key) in keys.items():
        grant = grants.get((session, key))
        if reporter != device or grant is None:
            continue
        out[str(session)] = {"grant_id": str(grant[0]), "boot_key": _key(key), "sealed": b64u_encode(grant[1])}
    return out


def session_served(connection: Connection, device: UUID, root_key: bytes, session_id: str) -> bool:
    """`device` serves the session through the relay: a valid central executor that announced `central.relay`, and the
    session is one the hub lists to it."""
    if not serves(connection, device, root_key):
        return False
    return any(item["session_id"] == session_id for item in listed(connection, device, root_key))
