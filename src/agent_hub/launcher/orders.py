"""The hub's bounded order queue per device for the minimal VM launcher (ADR-2020 sections 3 and 4, ML-03).

`hub.launcher_order` (migration `20261222201830_launcher_orders`) holds one row per order, never deleted (E-66):

- `enqueue` (for the producers of later packages, ML-09 and ML-10; no route queues an order): one order of a closed
  kind for a platform device, its parameters checked by the contract (`models.PARAMS`), `queued` until `expires_at`.
  The order's ID is its idempotency key: the same ID with the same order returns the stored one and queues and audits
  nothing, also after the order ended (its boot data, cleared then, are compared only while it is queued); the same ID
  with another order is `OrderConflict`. A device holds at most `QUEUE_MAX` queued orders (`QueueFull`), and
  the count is taken under a transaction-scoped advisory lock of that device that is never waited for (`QueueBusy`:
  another producer queues for the device at this moment, the producer tries again in its next round), so the bound
  holds without a wait (ADR-1191 section 3). Each queued order is audited `device.launcher_order` `queued`.
- `open_orders` / `wire` (`GET /v1/device/launcher/orders`): the device's queued orders whose `expires_at` has not
  passed, oldest first, each signed by the hub's key (section 4: the launcher checks the signature and the schema
  before it acts). The signature is Ed25519 over `SIGNED_PREFIX` and the canonical JSON of the order without `key_id`
  and `sig` (`agent_hub.crypto.encoding.canonical`); it is computed when the order is served, from the stored row,
  and Ed25519 is deterministic, so every hand-out of one order carries the same bytes. A start names the hub's
  `RESERVE_GIB` (`reserve_gib`), set when it is served and never stored, so no producer chooses it.
- `record_result` (`POST /v1/device/launcher/orders/{id}/result`): the first result of a queued order ends it `done`
  or `failed` (its fault and tail), clears the boot data and is audited; a result of an order that ended already -
  a repeat, a different late one, or one after the expiry - changes nothing and answers the recorded state
  (`unchanged`). An order of another device, or none, is `404 not_found`. The queued order's row is claimed first
  without waiting (`FOR NO KEY UPDATE NOWAIT`, as `agent_hub.workflows.status.place` claims a workflow's row): while
  another transaction holds it - a second result, or the job `launcher.expire` before its commit - the request changes
  nothing and answers `503 unavailable` with `Retry-After: 1` (`agent_hub.errors.busy`), so neither result nor job is
  waited for (ADR-1191), and the launcher keeps the result and sends it again; the update after the claim is one
  conditional statement (`state = 'queued'`), so two results end the order once. The order is read again only when the
  claim found no queued row or the update ended none; that read is a later snapshot (read committed), so an order it
  finds queued - committed by a producer meanwhile - is answered `busy` as well, never with the state `queued`, which
  is no answer of a result; the update itself checks no foreign key, because it keeps `device_id`.
- Every audit row of an order (`queued`, `done`, `failed`, `expired`) is written by `_record`, which never waits for the
  global audit lock (ADR-1191): appended at once while the lock is free, else stored in `hub.audit_read_wait` in the
  writer's transaction, and a step of an order whose earlier step still waits there waits behind it, so the steps of
  one order reach the chain in their order (`agent_hub.audit.readwait.record_targeted`).
- `expire` (the job `launcher.expire`): a queued order whose `expires_at` lies more than `RESULT_GRACE_S` back - the
  launcher began none of them, or its result is lost - ends `expired`, its boot data cleared, in batches of
  `SWEEP_LIMIT` rows locked with `SKIP LOCKED`, so the job never waits for a request's row.

The launcher decides nothing (E-76): it carries out an order or reports why not; whether an order is repeated, replaced
or given to another device is the hub's decision of a later package.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg.types.json import Jsonb
from pydantic import BaseModel, ValidationError

from agent_core.signing import HubSigner
from agent_hub.audit import readwait
from agent_hub.audit.chain import AuditRow
from agent_hub.audit.recorder import deferred, unchanged
from agent_hub.crypto.encoding import b64u_decode, b64u_encode, canonical, format_time
from agent_hub.errors import HubError, busy

from . import models
from .models import ResultRequest

Connection = psycopg.Connection[Any]

AUDIT = "device.launcher_order"
QUEUE_MAX = 32
"""Queued orders of one device at a time: eight times the launcher's concurrent `limactl` calls (L2), so a producer can
never pile up more work than the device carries out in a few report periods; the next order waits for the producer's
next round."""
ORDER_TTL = timedelta(minutes=5)
"""How long a launcher may begin a queued order (`expires_at`): it fetches every report period (15 s, E-71), so five
minutes are twenty fetches; a later begin is the fault `order_expired`, never an action."""
RESULT_GRACE_S = 900
"""After `expires_at`, how long the hub still waits for the result of an order the launcher may have begun: the longest
deadline of one order (an image download, L4) with room; then the job ends it `expired`."""
SWEEP_LIMIT = 100
"""Orders the job ends in one transaction."""
SIGNED_PREFIX = b"agent-launcher-order/v1\n"
"""The domain of the hub's signature of an order: no other signed text of the hub starts with it."""
REPORT_S = 15
"""The period of the launcher's report (E-71), named in every answer of the order route."""
RESERVE_GIB = 8
"""The room in GiB that must stay free on a device's VM volume after the launcher fetched the image of a start, for the
disks of the VMs there: the hub's one value, named in every start order it serves (`reserve_gib`); the launcher applies
it and has none of its own (E-76, ADR-2020 amendment of 2026-12-23)."""
RESERVED = "reserve_gib"
"""The start parameter that carries `RESERVE_GIB`: the hub sets it, a producer of orders never names it."""
QUEUED, DONE, FAILED, EXPIRED = "queued", "done", "failed", "expired"
COLUMNS = "id, device_id, kind, spec, boot, state, created_at, expires_at, ended_at, fault, tail"
_PLATFORM = "SELECT kind = 'platform' FROM hub.device WHERE id = %s"
_OPEN = (
    f"SELECT {COLUMNS} FROM hub.launcher_order WHERE device_id = %s AND state = 'queued' AND expires_at > %s"
    " ORDER BY created_at, id LIMIT %s"
)
_ONE = f"SELECT {COLUMNS} FROM hub.launcher_order WHERE id = %s"
_COUNT = "SELECT count(*) FROM (SELECT 1 FROM hub.launcher_order WHERE device_id = %s AND state = 'queued' LIMIT %s) q"
_LOCK = "SELECT pg_try_advisory_xact_lock(hashtextextended('launcher_order:' || %s::text, 0))"
_INSERT = (
    "INSERT INTO hub.launcher_order (id, device_id, kind, spec, boot, state, created_at, expires_at)"
    " VALUES (%s, %s, %s, %s, %s, 'queued', %s, %s) ON CONFLICT (id) DO NOTHING RETURNING id"
)
_CLAIM = (
    "SELECT 1 FROM hub.launcher_order WHERE id = %s AND device_id = %s AND state = 'queued' FOR NO KEY UPDATE NOWAIT"
)
"""The claim of a queued order's row before its result, never waited for (module docstring): `LockNotAvailable` while
another result or the job `launcher.expire` holds the row; the lock of an update of the row (`_END`), which excludes
both, as `agent_hub.sessions.taskstate.ROW_LOCK` does for a task's writers."""
_END = (
    "UPDATE hub.launcher_order SET state = %s, ended_at = %s, fault = %s, tail = %s, boot = NULL"
    " WHERE id = %s AND device_id = %s AND state = 'queued' RETURNING kind"
)
_EXPIRE = (
    "UPDATE hub.launcher_order o SET state = 'expired', ended_at = %(now)s, boot = NULL FROM (SELECT id FROM"
    " hub.launcher_order WHERE state = 'queued' AND expires_at < %(before)s ORDER BY expires_at LIMIT %(limit)s"
    " FOR UPDATE SKIP LOCKED) due WHERE o.id = due.id RETURNING o.id, o.device_id, o.kind"
)


class QueueFull(Exception):
    """The device holds `QUEUE_MAX` queued orders; nothing was queued."""


class QueueBusy(Exception):
    """Another producer queues for the device at this moment; nothing was queued, try again in the next round."""


class OrderConflict(Exception):
    """An order of this ID exists with other content; nothing was queued."""


class NotPlatform(Exception):
    """The device is unknown or no platform device (ADR-2020 section 2: the launcher runs on runner devices)."""


@dataclass(frozen=True)
class Order:
    """One row of `hub.launcher_order`."""

    id: UUID
    device_id: UUID
    kind: str
    spec: Mapping[str, Any]
    boot: bytes | None
    state: str
    created_at: datetime
    expires_at: datetime
    ended_at: datetime | None
    fault: str | None
    tail: str | None

    def params(self) -> dict[str, Any]:
        """The order's parameters as the contract names them: the stored spec, and for a start its boot data and the
        hub's `RESERVE_GIB`, which no stored spec holds."""
        found = dict(self.spec)
        if self.kind == "start":
            found[RESERVED] = RESERVE_GIB
            if self.boot is not None:
                found["boot"] = b64u_encode(self.boot)
        return found


def _order(row: tuple[Any, ...]) -> Order:
    order_id, device, kind, spec, boot, state, created_at, expires_at, ended_at, fault, tail = row
    return Order(
        id=order_id,
        device_id=device,
        kind=kind,
        spec=cast(Mapping[str, Any], spec),
        boot=None if boot is None else bytes(boot),
        state=state,
        created_at=created_at,
        expires_at=expires_at,
        ended_at=ended_at,
        fault=fault,
        tail=tail,
    )


def platform_device(connection: Connection, device: UUID) -> bool:
    """Whether `device` is a platform device: only a runner device of the platform runs the launcher (section 2);
    an organization's own device is the open decision O-2020-4."""
    row = connection.execute(_PLATFORM, (device,)).fetchone()
    return row is not None and bool(row[0])


def lock_queue(connection: Connection, device: UUID | str) -> bool:
    """The device's queue lock of `enqueue` in the caller's transaction, taken only when free (the lock is re-entrant
    within the transaction, so `enqueue` takes it again at once); False while another producer queues for the device.
    A producer that must look at the device's queued orders before it queues one (`agent_hub.images.store._deletes`:
    no delete of an image a queued start names) looks under it, so no order of another producer comes between."""
    row = connection.execute(_LOCK, (device,)).fetchone()
    return row is not None and bool(row[0])


def checked_params(kind: str, params: Mapping[str, Any]) -> dict[str, Any]:
    """The parameters of an order of `kind` as a producer names them, checked by the contract (`models.PARAMS`) with
    the hub's `RESERVE_GIB` for a start, and returned without it (it is set when the order is served, `Order.params`);
    `ValueError` otherwise, also for a producer that names the reserve itself."""
    model = models.PARAMS.get(kind)
    if model is None:
        raise ValueError(f"unknown order kind {kind!r}")
    if RESERVED in params:
        raise ValueError(f"{RESERVED} is the hub's value, never a producer's")
    given = {**params, RESERVED: RESERVE_GIB} if kind == "start" else dict(params)
    try:
        found: BaseModel = model.model_validate(given)
    except ValidationError as error:
        raise ValueError(f"order parameters out of the contract: {error.error_count()} errors") from None
    checked = found.model_dump(mode="json", exclude_none=True)
    checked.pop(RESERVED, None)
    return checked


def _audit(
    row: Order | tuple[UUID, UUID, str], event: str, now: datetime, actor: tuple[str, UUID | None], fault: str | None
) -> AuditRow:
    order_id, device, kind = (row.id, row.device_id, row.kind) if isinstance(row, Order) else row
    return AuditRow(
        at=now,
        actor_kind=actor[0],
        actor_id=actor[1],
        action=AUDIT,
        result="ok",
        device_id=device,
        target_kind="launcher_order",
        target_id=str(order_id),
        detail={"order_id": str(order_id), "kind": kind, "event": event, "fault": fault},
    )


def _record(connection: Connection, rows: list[AuditRow]) -> None:
    """The audit rows of one step, never waiting for the global audit lock (ADR-1191): appended at once while it is
    free, else stored in the writer's transaction to wait for their place, in the order of their order
    (`agent_hub.audit.readwait.record_targeted`); a request whose row waits declares its audit deferred, so the write
    log adds no row of its own."""
    if readwait.record_targeted(connection, rows):
        deferred()


def enqueue(
    connection: Connection,
    device: UUID,
    kind: str,
    params: Mapping[str, Any],
    *,
    now: datetime,
    order_id: UUID,
    ttl: timedelta = ORDER_TTL,
) -> Order:
    """Queue one order for `device` inside the caller's transaction (module docstring); the stored order."""
    if order_id.version != 7:
        raise ValueError("an order's ID is a UUIDv7 (contracts/launcher/objects.json#/$defs/order)")
    checked = checked_params(kind, params)
    boot = b64u_decode(checked.pop("boot")) if kind == "start" else None
    if not platform_device(connection, device):
        raise NotPlatform(str(device))
    if not connection.execute(_LOCK, (device,)).fetchone()[0]:  # type: ignore[index]
        raise QueueBusy(str(device))
    existing = connection.execute(_ONE, (order_id,)).fetchone()
    if existing is not None:
        return _repeated(_order(existing), device, kind, checked, boot)
    (count,) = cast(tuple[int], connection.execute(_COUNT, (device, QUEUE_MAX)).fetchone())
    if count >= QUEUE_MAX:
        raise QueueFull(str(device))
    inserted = connection.execute(_INSERT, (order_id, device, kind, Jsonb(checked), boot, now, now + ttl)).fetchone()
    order = _order(cast(tuple[Any, ...], connection.execute(_ONE, (order_id,)).fetchone()))
    if inserted is None:
        # another transaction stored this ID between the read and the insert (`ON CONFLICT DO NOTHING`): the order
        # exists already, so it is the repeat path, and the producer that stored it audited it
        return _repeated(order, device, kind, checked, boot)
    _record(connection, [_audit(order, QUEUED, now, ("hub", None), None)])
    return order


def _repeated(stored: Order, device: UUID, kind: str, spec: Mapping[str, Any], boot: bytes | None) -> Order:
    """The stored order of a repeated `enqueue` of its ID, or `OrderConflict` when it is another order. The boot data
    are compared only while the order is queued: its end clears them (D-2020-9), so an ended start is the same order
    when its device, kind and parameters are."""
    same = (stored.device_id, stored.kind, dict(stored.spec)) == (device, kind, dict(spec))
    if not same or (stored.state == QUEUED and stored.boot != boot):
        raise OrderConflict(str(stored.id))
    return stored


def open_orders(connection: Connection, device: UUID, now: datetime) -> list[Order]:
    """The device's queued orders that may still begin, oldest first, at most `QUEUE_MAX` (one probe of
    `launcher_order_queued`)."""
    return [_order(row) for row in connection.execute(_OPEN, (device, now, QUEUE_MAX)).fetchall()]


def unsigned(order: Order) -> dict[str, Any]:
    """The order as the launcher reads it, without its signature (`contracts/launcher/objects.json#/$defs/order`)."""
    return {
        "schema": models.SCHEMA_ORDER,
        "id": str(order.id),
        "device_id": str(order.device_id),
        "kind": order.kind,
        "created_at": format_time(order.created_at),
        "expires_at": format_time(order.expires_at),
        "params": order.params(),
    }


def signed_text(body: Mapping[str, Any]) -> bytes:
    """What the hub signs: `SIGNED_PREFIX` and the canonical JSON of the order without `key_id` and `sig`."""
    return SIGNED_PREFIX + canonical({key: value for key, value in body.items() if key not in ("key_id", "sig")})


def wire(order: Order, signer: HubSigner) -> dict[str, Any]:
    """The signed order of `GET /v1/device/launcher/orders`."""
    body = unsigned(order)
    return {**body, "key_id": signer.key_id, "sig": signer.sign(signed_text(body))}


def record_result(
    connection: Connection, device: UUID, order_id: UUID, body: ResultRequest, *, now: datetime
) -> dict[str, Any]:
    """`POST /v1/device/launcher/orders/{id}/result` (module docstring): `{state}`, or `agent_hub.errors.busy` while
    another transaction holds the queued order's row (`_CLAIM`) or the order is still queued after it."""
    state = DONE if body.outcome == "done" else FAILED
    try:
        claimed = connection.execute(_CLAIM, (order_id, device)).fetchone()
    except psycopg.errors.LockNotAvailable:
        # a second result or the job `launcher.expire` holds the row: nothing changed, and the launcher keeps the
        # result and sends it again after the pause (`503 unavailable` with `Retry-After: 1`)
        raise busy() from None
    ended: tuple[Any, ...] | None = None
    if claimed is not None:
        ended = connection.execute(_END, (state, now, body.fault, body.tail, order_id, device)).fetchone()
    if ended is not None:
        row = (order_id, device, str(ended[0]))
        _record(connection, [_audit(row, state, now, ("device", device), body.fault)])
        return {"state": state}
    found = connection.execute(_ONE, (order_id,)).fetchone()
    if found is None or _order(found).device_id != device:
        raise HubError("not_found")
    order = _order(found)
    if order.state == QUEUED:
        # a queued order this later statement sees but the claim did not (read committed: a producer committed it
        # between the two), or one the update did not end: no state to answer, so the launcher sends the result again
        raise busy()
    unchanged()  # a repeated or late result of an order that ended: the recorded state, nothing changes
    return {"state": order.state}


def expire(connection: Connection, now: datetime) -> list[tuple[UUID, UUID, str]]:
    """End up to `SWEEP_LIMIT` overdue queued orders `expired` and audit each (module docstring)."""
    before = now - timedelta(seconds=RESULT_GRACE_S)
    rows = connection.execute(_EXPIRE, {"now": now, "before": before, "limit": SWEEP_LIMIT}).fetchall()
    ended = [(cast(UUID, row[0]), cast(UUID, row[1]), str(row[2])) for row in rows]
    if ended:
        _record(connection, [_audit(row, EXPIRED, now, ("hub", None), None) for row in ended])
    return ended
