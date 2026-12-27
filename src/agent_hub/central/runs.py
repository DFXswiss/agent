"""The central executor's side of the model access of placed test runs (ADR-2970, ADR-538 section 3a); what a run asks
for and what its target gets is `agent_hub.runplace.relay`.

- **The list** (`listed`, `central.relay.runs` of `GET /v1/device/state`): for an executor that serves the relay
  (`agent_hub.central.relay.serves`), every live attempt (`accepted`, `running`) whose lease has not run out, whose
  operation asked for model access and whose VM named its key, with the session's current access order
  (`agent_hub.models.access.orders`), its family and `grant_id`, the attempt's one grant. The lease counts here itself:
  an attempt whose target and source both went silent keeps its state, because nobody asks after it any more, and its
  grant has to end all the same. An attempt whose grant another executor issued is not listed to this one: a run has
  one grant for good, so no second executor ever takes it over.
- **The grants** (`store_grants`, `POST /v1/device/run-relay-grants`): stored only from an executor that serves the
  relay, for an attempt the hub lists to it, for that attempt's key, and once per attempt; the same grant posted again
  (an answer that was lost) counts as stored. The hub stores ciphertext it cannot open; a push that holds text that is
  no canonical base64url is `400 request_invalid` and stores nothing. The grants of sessions
  (`hub.relay_grant`) are another table: a run never replaces the grant of its session.
- **The usage** (`facts`, outbox item `run_usage`): only the executor that issued the run's grant may report what it
  used, also after the run ended - its last request may end with the run.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any, cast
from uuid import UUID

from agent_hub.audit import recorder
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.central import relay
from agent_hub.crypto.encoding import b64u_decode, b64u_encode
from agent_hub.crypto.errors import CryptoError
from agent_hub.errors import HubError
from agent_hub.outbox.base import ItemContext, SessionFacts
from agent_hub.runplace.store import lease_floor

Connection = relay.Connection
GRANTED = "granted"
LIMIT = 100
"""The runs one device state lists (`contracts/api/device-state.response.json`): those with a grant first, because the
executor ends the grant of a run it no longer finds, then the oldest; a later one follows when one of them ended. As
many as one post of grants takes."""

LIVE_RUNS = (
    "SELECT p.id, p.session_id, s.org_id, s.owner_id, k.run_key, a.models, a.max_tokens, s.bound_family,"
    " s.model_access, COALESCE(sc.provider_family, c.provider_family), g.grant_id, g.executor_id"
    " FROM hub.run_placement p JOIN hub.run_relay_key k ON k.placement_id = p.id"
    " JOIN hub.run_relay_ask a ON a.operation_id = p.operation_id JOIN hub.session s ON s.id = p.session_id"
    " LEFT JOIN hub.task_combination c ON c.task_id = s.task_id"
    " LEFT JOIN hub.session_combination sc ON sc.session_id = s.id"
    " LEFT JOIN hub.run_relay_grant g ON g.placement_id = p.id"
    " WHERE p.state IN ('placed', 'accepted', 'running') AND p.state <> 'placed' AND p.expires_at > %s"
    " AND (g.executor_id IS NULL OR g.executor_id = %s) ORDER BY g.grant_id IS NULL, p.created_at, p.id LIMIT %s"
)
"""The live attempts with a key, from the partial index of the live attempts (`run_placement_live`: its predicate is
written out so the planner takes it)."""
RUNS = (
    "SELECT p.id, p.state IN ('accepted', 'running') AND p.expires_at > %s, k.run_key, g.grant_id, g.executor_id"
    " FROM hub.run_placement p"
    " JOIN hub.run_relay_key k ON k.placement_id = p.id LEFT JOIN hub.run_relay_grant g ON g.placement_id = p.id"
    " WHERE p.id = ANY(%s::uuid[])"
)
"""The attempts a push of grants names and whether each is live, read without a lock: a work start takes the lock of the
audit chain before it writes attempts, so this route, which appends its audit row last, must hold none of them. A grant
stored while its attempt ends is listed no more and ends with it."""
GRANT_INSERT = (
    "INSERT INTO hub.run_relay_grant (placement_id, grant_id, session_id, executor_id, sealed, created_at)"
    " SELECT p.id, %s, p.session_id, %s, %s, %s FROM hub.run_placement p WHERE p.id = %s"
    " ON CONFLICT DO NOTHING RETURNING grant_id"
)
FACTS = (
    "SELECT g.executor_id, s.org_id, s.wg_id, s.task_id, s.id, s.device_id, s.owner_id, s.model_access, s.model_id,"
    " s.created_at FROM hub.run_relay_grant g JOIN hub.session s ON s.id = g.session_id WHERE g.placement_id = %s"
)


def listed(connection: Connection, executor: UUID, now: datetime) -> list[dict[str, Any]]:
    """`central.relay.runs` for `executor` at `now` (module docstring); the caller checked that it serves the relay. Two
    statements, one while no run asks for model access."""
    rows = connection.execute(LIVE_RUNS, (lease_floor(now), executor, LIMIT)).fetchall()
    if not rows:
        return []
    from agent_hub.models import access  # noqa: PLC0415 - the decision imports this area's store

    orders = access.orders(connection, {cast(UUID, row[1]) for row in rows})
    out = []
    for row in rows:
        order = orders.get(str(row[1]))
        family = relay.family_of(row[7], row[8] or (None if order is None else order["kind"]), row[9])
        if family is None:
            continue  # the session lost its access before it was bound to a family: no executor can serve the run
        out.append(
            {
                "placement_id": str(row[0]),
                "session_id": str(row[1]),
                "org_id": str(row[2]),
                "owner_id": str(row[3]),
                "run_key": b64u_encode(bytes(row[4])),
                "model": {"models": list(row[5]), "max_tokens": int(row[6])},
                "family": family,
                "access": order,
                "grant_id": None if row[10] is None else str(row[10]),
            }
        )
    return out


def _refused(row: Any, item: Mapping[str, str], executor: UUID) -> str | None:
    """Why the grant of `item` is not stored for the attempt `row` (`RUNS`); None: it is, or it is stored already."""
    if row is None or not row[1]:
        return relay.NOT_LISTED
    if b64u_encode(bytes(row[2])) != item["run_key"]:
        return relay.STALE_KEY
    if row[3] is not None and (str(row[3]) != item["grant_id"] or row[4] != executor):
        return GRANTED
    return None


def _opened(items: Iterable[Mapping[str, str]]) -> list[tuple[Mapping[str, str], bytes]]:
    """Each item with the bytes of its ciphertext, before anything is read or written: the pattern of the route admits
    text that is no canonical base64url."""
    try:
        return [(item, b64u_decode(item["sealed"])) for item in items]
    except CryptoError:
        raise HubError("request_invalid") from None


def store_grants(
    connection: Connection, executor: UUID, root_key: bytes, items: Iterable[Mapping[str, str]], online: relay.Online
) -> dict[str, Any]:
    """Store the grants a central executor issued for runs (module docstring); `{stored, refused}`."""
    entries = _opened(items)
    if not relay.serves(connection, executor, root_key, online):
        recorder.unchanged()
        refused = [{"grant_id": item["grant_id"], "reason": relay.NOT_CENTRAL} for item, _ in entries]
        return {"stored": [], "refused": refused}
    asked = sorted({item["placement_id"] for item, _ in entries})
    found = connection.execute(RUNS, (lease_floor(online.now), asked)).fetchall()
    rows: dict[str, Any] = {str(row[0]): row for row in found}
    stored: list[str] = []
    refused = []
    added = 0
    for item, sealed in entries:
        row = rows.get(item["placement_id"])
        reason = _refused(row, item, executor)
        if reason is None and row is not None and row[3] is None:
            values = (item["grant_id"], executor, sealed, online.now, item["placement_id"])
            if connection.execute(GRANT_INSERT, values).fetchone() is None:
                reason = GRANTED  # the grant ID belongs to another run, or the run took a grant meanwhile
            else:
                rows[item["placement_id"]] = (*row[:3], UUID(item["grant_id"]), executor)
                added += 1
        if reason is None:
            stored.append(item["grant_id"])
        else:
            refused.append({"grant_id": item["grant_id"], "reason": reason})
    if added:
        detail = {"stored": added, "refused": len(refused)}
        append_audit(
            connection,
            AuditRow(
                at=online.now,
                actor_kind="device",
                action="relay_grant.put",
                result="ok",
                device_id=executor,
                detail=detail,
            ),
        )
    else:
        recorder.unchanged()
    return {"stored": stored, "refused": refused}


def facts(item: ItemContext, placement_id: str) -> SessionFacts:
    """The session a `run_usage` item is booked to (module docstring): `404 not_found` for a run without a grant,
    `403 forbidden` for any device but the executor that issued it. Read once per item for the handlers of its chain
    (`agent_hub.outbox.base.ItemContext.sessions`)."""
    found = item.sessions.get(placement_id)
    if found is None:
        row = item.connection.execute(FACTS, (placement_id,)).fetchone()
        if row is None:
            raise HubError("not_found")
        if row[0] != item.device:
            raise HubError("forbidden")
        found = SessionFacts(*row[1:])
        item.sessions[placement_id] = found
    return found
