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
  family (the pinned family of a task pinned to `openai` or `google`, ADR-1027, whose session the hub binds to no
  Claude family; else `hub.session.bound_family`; an unbound session takes the family of its order's kind,
  `agent_hub.models.access.GATEWAY`), and `grant_id`: the newest grant stored for its current key when this executor
  issued it, null when there is none or its executor no longer serves the relay - no longer a valid central executor
  that announces `central.relay`, or not online (`serves`, the online check of `agent_hub.central.store.online`;
  ADR-538 section 1: any executor answers - a session is never stranded at a failed or crashed one). A session
  whose newest grant belongs to **another** valid executor is not listed to this one: each session is served by one
  executor, and the executor that no longer finds a session in its list ends its grant. The executor issues a new
  grant for a listed session whose `grant_id` is null or names a grant it does not hold live (it lost it, or ended it
  while the session was briefly out of its list). Every live session is listed (paged, `PAGE` rows per query).
  Devices of an organization are never listed (D-538-1).
- **Grants** (`store_grants`, `POST /v1/device/relay-grants`): an item is stored only from a valid central executor
  that announced `central.relay`, for a session the hub lists to it (`not_listed` otherwise) and for the session's
  current boot key (`stale_key` otherwise); appended to `hub.relay_grant`, the newest per session and key counts. A
  push that holds text that is no canonical base64url is `400 request_invalid` and stores nothing (`opened`).
- **The grant for a runner** (`grants_for`, `sessions[].relay`): the newest grant of each of the device's sessions
  sealed to the key the device reported last, only for a runner that announced `model.relay` and only while the
  grant's executor is valid.
- **Reports of the relay** (`session_served`, one session at a time): `access_observation` and `access_refused` of a
  central executor are taken for a session whose newest grant it issued while it is valid and announces
  `central.relay`. For such a session (`relayed`) the hub takes `access_observation` **only** from that executor:
  what the session's own runner reports about it is the relay's answer seen by the guest (also the relay's own `401`
  for an ended grant), never a fact about the owner's access.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_hub.agents.combinations import PROGRAM_FAMILIES
from agent_hub.audit import recorder
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.central import store
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.db import kept
from agent_hub.device.features import announced
from agent_hub.errors import HubError

Connection = psycopg.Connection[Any]
RELAY = "relay"
FEATURE = "central.relay"
RUNNER_FEATURE = "model.relay"
NOT_CENTRAL, NOT_LISTED, STALE_KEY = "not_central", "not_listed", "stale_key"
FAMILY_OF_GATEWAY = {"anthropic": "claude", "openrouter": "openrouter"}
"""The provider family (ADR-791) of a gateway upstream of `agent_hub.models.access.GATEWAY`, for a session the hub has
not bound yet."""
PAGE = 1000
FIRST = UUID(int=0)
SEALED_RE = re.compile(r"^[A-Za-z0-9_-]{64,4096}$")

KEY_INSERT = "INSERT INTO hub.relay_key (session_id, device_id, boot_key, reported_at) VALUES (%s, %s, %s, %s)"
CURRENT_KEYS = (
    "SELECT DISTINCT ON (session_id) session_id, device_id, boot_key FROM hub.relay_key"
    " WHERE session_id = ANY(%s::uuid[]) ORDER BY session_id, reported_at DESC, id DESC"
)
NEWEST_GRANTS = (
    "SELECT DISTINCT ON (session_id, boot_key) session_id, boot_key, grant_id, sealed, executor_id"
    " FROM hub.relay_grant WHERE session_id = ANY(%s::uuid[])"
    " ORDER BY session_id, boot_key, created_at DESC, grant_id DESC"
)
GRANT_INSERT = (
    "INSERT INTO hub.relay_grant (grant_id, session_id, executor_id, boot_key, sealed, created_at)"
    " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (grant_id) DO NOTHING"
)
SESSION_COLUMNS = (
    "s.id, s.device_id, s.org_id, s.owner_id, s.bound_family, s.model_access,"
    " COALESCE(sc.provider_family, c.provider_family)"
)
LIVE_FROM = (
    " FROM hub.session s JOIN hub.device d ON d.id = s.device_id"
    " LEFT JOIN hub.task_combination c ON c.task_id = s.task_id"
    " LEFT JOIN hub.session_combination sc ON sc.session_id = s.id"
    " WHERE s.state NOT IN ('stopped', 'failed') AND d.kind = 'platform' AND %s = ANY(d.features)"
)
"""The live sessions of platform devices that announced a feature. The ended states are written out: they are the
predicate of the partial index `session_live`, so the list reads the live sessions and not every session ever kept
(ADR-1191)."""
LIVE_SESSIONS = f"SELECT {SESSION_COLUMNS}{LIVE_FROM} AND s.id > %s ORDER BY s.id LIMIT %s"
"""One page of the live sessions the relay may serve, after the session ID `%s` (keyset paging: every row is read)."""
LIVE_SESSION = f"SELECT {SESSION_COLUMNS}{LIVE_FROM} AND s.id = %s"

Grant = tuple[UUID, bytes, UUID]
"""The newest grant of a session and key: its ID, its sealed bytes and the executor that issued it."""


def _key(value: bytes) -> str:
    return b64u_encode(value)


def record_key(connection: Connection, device: UUID, session: UUID, boot_key: str, at: datetime) -> bool:
    """Keep the boot key a runner reported for a session that runs on it (module docstring); True when it is a new
    current key of the session (another device or another key than its newest row), which the executors must seal a
    grant to (`agent_hub.models.outbox.relay_key` tells them)."""
    try:
        raw = b64u_decode(boot_key, 32)
    except CryptoError:
        raise HubError("params_invalid") from None
    before = _current_keys(connection, [session]).get(session)
    connection.execute(KEY_INSERT, (session, device, raw, at))
    return before != (device, raw)


def executors_to_tell(connection: Connection, root_key: bytes, online: Online) -> list[UUID]:
    """The executors that serve the relay now (`store.serving` of `relay`, online by `store.online`), by ID: they
    read their list again when a session got a new boot key, instead of at their next pass."""
    found = store.serving(connection, root_key, store.RELAY)
    return store.online(connection, found, now=online.now, online_seconds=online.seconds)


@dataclass(frozen=True)
class Online:
    """The hub time and `AGENT_HUB_DEVICE_ONLINE_SECONDS`: an executor serves only while it is online
    (`agent_hub.central.store.online`)."""

    now: datetime
    seconds: int


def serves(connection: Connection, device: UUID, root_key: bytes, online: Online) -> bool:
    """`device` is a valid central executor that announced `central.relay` and is online (`store.online`, the check of
    `store.candidates`): a crashed or disconnected executor keeps its certificate and its features, but serves
    nothing, so its sessions go to another executor (ADR-538 section 1)."""
    return device in _serving(connection, [device], root_key, online)


def _current_keys(connection: Connection, sessions: Iterable[UUID]) -> dict[UUID, tuple[UUID, bytes]]:
    rows = kept.rows(connection, grant_reads(sessions)[0])
    return {cast(UUID, row[0]): (cast(UUID, row[1]), bytes(row[2])) for row in rows}


def grant_reads(sessions: Iterable[UUID | str]) -> tuple[kept.Read, kept.Read]:
    """The reads of `_current_keys` and `_newest_grants`, which `grants_for` needs of a runner with `model.relay`."""
    wanted = sorted({str(session) for session in sessions})
    return kept.Read(CURRENT_KEYS, (wanted,)), kept.Read(NEWEST_GRANTS, (wanted,))


def _newest_grants(connection: Connection, sessions: Iterable[UUID]) -> dict[tuple[UUID, bytes], Grant]:
    rows = kept.rows(connection, grant_reads(sessions)[1])
    return {
        (cast(UUID, row[0]), bytes(row[1])): (cast(UUID, row[2]), bytes(row[3]), cast(UUID, row[4])) for row in rows
    }


def _serving(connection: Connection, executors: Iterable[UUID], root_key: bytes, online: Online) -> set[UUID]:
    """The executors among `executors` that serve the relay now (`serves`), whatever their number from one read
    (`store.executor_facts`); none without a statement for no executor."""
    asked = set(executors)
    if not asked:
        return set()
    valid = store.executor_facts(connection, root_key)
    return {
        found.device
        for found in valid.values()
        if found.device in asked and found.takes(store.RELAY) and found.online(online.now, online.seconds)
    }


def _live_rows(connection: Connection) -> list[Any]:
    """Every live session the relay may serve, page by page (module docstring)."""
    rows: list[Any] = []
    after = FIRST
    while True:
        page = connection.execute(LIVE_SESSIONS, (RUNNER_FEATURE, after, PAGE)).fetchall()
        rows.extend(page)
        if len(page) < PAGE:
            return rows
        after = cast(UUID, page[-1][0])


def _family(bound: str | None, model_access: str | None, pinned: str | None = None) -> str | None:
    if pinned in PROGRAM_FAMILIES:
        # ADR-1027: a task pinned to `openai` or `google` runs that family only - its pin is the session's binding (for
        # `openai` also since it left the relayed families: the relay serves it only while an executor is online)
        return pinned
    if bound is not None:
        return bound
    from agent_hub.models import access  # noqa: PLC0415 - the decision imports this area's store

    gateway = None if model_access is None else access.GATEWAY.get(model_access)
    return None if gateway is None else FAMILY_OF_GATEWAY.get(gateway)


def family_of(bound: str | None, model_access: str | None, pinned: str | None = None) -> str | None:
    """The provider family of a session (module docstring, "The list for a central executor"), also of the session of a
    placed test run (`agent_hub.central.runs`, ADR-2970)."""
    return _family(bound, model_access, pinned)


def listed(connection: Connection, executor: UUID, root_key: bytes, online: Online) -> list[dict[str, Any]]:
    """`central.relay.sessions` for `executor` (module docstring); empty for any other device."""
    if not serves(connection, executor, root_key, online):
        return []
    sessions = {cast(UUID, row[0]): row for row in _live_rows(connection)}
    keys = _current_keys(connection, sessions)
    grants = _newest_grants(connection, sessions)
    valid = _serving(connection, (grant[2] for grant in grants.values() if grant[2] != executor), root_key, online)
    valid.add(executor)
    from agent_hub.models import access  # noqa: PLC0415 - the decision imports this area's store

    found_orders = access.orders(connection, list(keys))
    out = []
    for session, (device, key) in sorted(keys.items()):
        row = sessions[session]
        family = _family(row[4], row[5], row[6])
        if device != row[1] or family is None:
            continue  # a key of a former device of the session, or a session without a family yet
        grant = grants.get((session, key))
        if grant is not None and grant[2] != executor and grant[2] in valid:
            continue  # served by another valid executor
        if grant is not None and grant[2] != executor:
            grant = None  # its executor failed or stopped serving: a new grant is ordered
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


def opened(items: Iterable[Mapping[str, str]]) -> list[tuple[Mapping[str, str], bytes]]:
    """Each item of a push of grants with the bytes of its ciphertext, before anything is read or written: the pattern
    of the two grant routes admits text that is no canonical base64url. Also for the grants of placed test runs
    (`agent_hub.central.runs`)."""
    try:
        return [(item, b64u_decode(item["sealed"])) for item in items]
    except CryptoError:
        raise HubError("request_invalid") from None


def store_grants(
    connection: Connection, executor: UUID, root_key: bytes, items: Iterable[Mapping[str, str]], online: Online
) -> dict[str, Any]:
    """Store the grants a central executor issued (module docstring); `{stored, refused}`."""
    entries, now = opened(items), online.now
    if not serves(connection, executor, root_key, online):
        recorder.unchanged()
        return {"stored": [], "refused": [{"grant_id": item["grant_id"], "reason": NOT_CENTRAL} for item, _ in entries]}
    known = {item["session_id"]: item for item in listed(connection, executor, root_key, online)}
    stored: list[str] = []
    refused: list[dict[str, str]] = []
    for item, sealed in entries:
        listing = known.get(item["session_id"])
        if listing is None:
            refused.append({"grant_id": item["grant_id"], "reason": NOT_LISTED})
            continue
        if listing["boot_key"] != item["boot_key"]:
            refused.append({"grant_id": item["grant_id"], "reason": STALE_KEY})
            continue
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


def grants_for(
    connection: Connection, device: UUID, sessions: Iterable[str], root_key: bytes, online: Online
) -> dict[str, dict[str, str]]:
    """`sessions[].relay` of the device's sessions (module docstring); empty for a runner without `model.relay`."""
    if not announced(connection, device, RUNNER_FEATURE):
        return {}
    wanted = [UUID(session) for session in sessions]
    keys = _current_keys(connection, wanted)
    grants = _newest_grants(connection, wanted)
    valid = _serving(connection, (grant[2] for grant in grants.values()), root_key, online)
    out: dict[str, dict[str, str]] = {}
    for session, (reporter, key) in keys.items():
        grant = grants.get((session, key))
        if reporter != device or grant is None or grant[2] not in valid:
            continue
        out[str(session)] = {"grant_id": str(grant[0]), "boot_key": _key(key), "sealed": b64u_encode(grant[1])}
    return out


def _current_grant(connection: Connection, session_id: str) -> Grant | None:
    """The newest grant for the current boot key of one live session the relay may serve; None without one."""
    try:
        session = UUID(session_id)
    except ValueError:
        return None
    row = connection.execute(LIVE_SESSION, (RUNNER_FEATURE, session)).fetchone()
    if row is None:
        return None
    found = _current_keys(connection, [session]).get(session)
    if found is None or found[0] != row[1]:
        return None
    return _newest_grants(connection, [session]).get((session, found[1]))


def session_served(connection: Connection, device: UUID, root_key: bytes, session_id: str, online: Online) -> bool:
    """`device` serves the session through the relay (module docstring): it issued the newest grant for the
    session's current key and serves the relay now (`serves`). One session is checked."""
    grant = _current_grant(connection, session_id)
    return grant is not None and grant[2] == device and serves(connection, device, root_key, online)


def relayed(connection: Connection, root_key: bytes, session_id: str, online: Online) -> bool:
    """The session runs through the relay now (module docstring): the executor of the newest grant for its current
    key serves the relay now (`serves`)."""
    grant = _current_grant(connection, session_id)
    return grant is not None and serves(connection, grant[2], root_key, online)
