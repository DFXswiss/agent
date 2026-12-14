"""The webhooks and deliveries in the hub database (ADR-798 A1.2, A1.3a).

Migrations `0100_github_webhooks` and `0102_github_delivery_sealed`.

- `create_hook`: a new hook of a GitHub owner with a fresh random secret (`SECRET_BYTES` from `secrets`); a rotation
  (an active hook of the same owner exists) keeps the older ones valid for `ROTATE_GRACE_S` and then retires them,
  so GitHub can be switched to the new secret without a gap. At most `MAX_ACTIVE` hooks are active at once.
- `retire_hook`: ends a hook now (its row stays, E-66).
- `active_secrets`: the hooks a delivery may be signed with at `now`, newest first (bounded by `MAX_ACTIVE`).
- `record`: stores a verified delivery once (`seq` one above the highest under `LOCK`, so commit order is `seq` order);
  a known delivery ID is a replay (`False`). Its routed fields are kept only sealed for the platform key
  (`sealed_fields`); the hub stores no repository, commit or pull request in the clear (04-crypto.md section 7).
- `count`: counts a received delivery per UTC day and event, a refused one per UTC day and reason, and a stored one
  whose hand-off to the pull reader failed (`HANDOFF_FAILED`, `agent_hub.pulls.handoff`) per UTC day and event
  (migration `20261214184152_handoff_failed_count`).
- `feed`: the deliveries after a `seq` for the platform devices, and the active hooks with their last delivery.
- `hooks`: the list for an operator (never the secret).
- `measure`: what the monitoring textfile shows (`agent_hub.storage.textfile`).
"""

from __future__ import annotations

import secrets as random
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.crypto import platformkey
from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.errors import HubError
from agent_hub.webhooks.deliveries import Delivery

SECRET_BYTES = 32
MAX_ACTIVE = 20
"""Active hooks at most: a delivery is compared with every active secret."""
ROTATE_GRACE_S = 86_400
"""How long the older hooks of an owner stay valid after a new one is created (a rotation)."""
FEED_LIMIT = 500
MAX_LISTED = 100
"""Hooks in one list answer, newest first; `truncated` says that older ones were left out."""
LAG_WINDOW_S = 3600
"""The deliveries whose lag the textfile measures: those received in the last hour."""
LOCK = "SELECT pg_advisory_xact_lock(hashtext('hub.github_delivery'))"
HANDOFF_FAILED = "handoff_failed"
"""The outcome of a stored delivery whose hand-off to the pull reader failed; its reason is the event."""


@dataclass(frozen=True)
class Hook:
    id: UUID
    owner: str
    secret: bytes


def _active(now: datetime) -> tuple[str, dict[str, Any]]:
    return "(retired_at IS NULL OR retired_at > %(now)s)", {"now": now}


def active_secrets(connection: Any, now: datetime) -> list[Hook]:
    """The hooks that verify a delivery at `now`, newest first."""
    where, params = _active(now)
    rows = connection.execute(
        f"SELECT id, owner, secret FROM hub.github_hook WHERE {where} ORDER BY created_at DESC, id DESC LIMIT %(n)s",
        {**params, "n": MAX_ACTIVE},
    ).fetchall()
    return [Hook(UUID(str(row[0])), str(row[1]), bytes(row[2])) for row in rows]


def create_hook(connection: Any, owner: str, user: UUID, now: datetime) -> tuple[UUID, bytes, list[UUID]]:
    """A new hook of `owner` (module docstring): `(id, secret, the hooks it rotates)`."""
    connection.execute("SELECT pg_advisory_xact_lock(hashtext('hub.github_hook'))")
    where, params = _active(now)
    count = connection.execute(f"SELECT count(*) FROM hub.github_hook WHERE {where}", params).fetchone()
    if int(count[0]) >= MAX_ACTIVE:
        raise HubError("quota_exceeded")
    until = now + timedelta(seconds=ROTATE_GRACE_S)
    rotated = connection.execute(
        "UPDATE hub.github_hook SET retired_at = %(until)s WHERE owner = %(owner)s"
        " AND (retired_at IS NULL OR retired_at > %(until)s) RETURNING id",
        {"until": until, "owner": owner},
    ).fetchall()
    hook_id = UUID(uuid7(int(now.timestamp() * 1000)))
    secret = random.token_bytes(SECRET_BYTES)
    connection.execute(
        "INSERT INTO hub.github_hook (id, owner, secret, created_at, created_by) VALUES (%s, %s, %s, %s, %s)",
        (hook_id, owner, secret, now, user),
    )
    return hook_id, secret, sorted(UUID(str(row[0])) for row in rotated)


def retire_hook(connection: Any, hook_id: UUID, now: datetime) -> bool:
    """End the hook now; False when there is no such active hook."""
    where, params = _active(now)
    found = connection.execute(
        f"UPDATE hub.github_hook SET retired_at = %(now)s WHERE id = %(id)s AND {where} RETURNING id",
        {**params, "id": hook_id},
    ).fetchone()
    return found is not None


def sealed_fields(connection: Any, seq: int, found: Delivery) -> tuple[int | None, str | None]:
    """`(epoch, sealed)`: the routed fields of delivery `seq` sealed for the newest certified epoch of the platform key
    (`platformkey.seal_github_delivery`); `(None, None)` without a certified epoch or when the delivery names nothing to
    route by - the hub keeps no repository, commit or pull request in the clear."""
    fields: dict[str, object] = {
        "head_sha": found.head_sha,
        "number": found.number,
        "repo": found.repo,
        "state": found.state,
    }
    if all(value is None for value in fields.values()):
        return None, None
    newest = connection.execute("SELECT epoch, kem FROM hub.platform_key ORDER BY epoch DESC LIMIT 1").fetchone()
    if newest is None:
        return None, None
    epoch = int(newest[0])
    return epoch, platformkey.seal_github_delivery(bytes(newest[1]), epoch=epoch, seq=seq, fields=fields)


def record(connection: Any, delivery_id: str, hook: UUID, found: Delivery, now: datetime) -> int | None:
    """Store a verified delivery; its `seq`, None for a delivery ID that is stored already (a replay)."""
    connection.execute(LOCK)
    if connection.execute("SELECT 1 FROM hub.github_delivery WHERE delivery_id = %s", (delivery_id,)).fetchone():
        return None
    top = connection.execute("SELECT COALESCE(max(seq), 0) FROM hub.github_delivery").fetchone()
    seq = int(top[0]) + 1
    epoch, sealed = sealed_fields(connection, seq, found)
    connection.execute(
        "INSERT INTO hub.github_delivery (seq, delivery_id, hook_id, event, action, epoch, sealed, sent_at,"
        " received_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (seq, delivery_id, hook, found.event, found.action, epoch, sealed, found.sent_at, now),
    )
    return seq


def count(connection: Any, outcome: str, reason: str, now: datetime) -> None:
    """Count one delivery for the UTC day of `now`: `received` by its event, `refused` by the reason, `HANDOFF_FAILED`
    by its event."""
    connection.execute(
        "INSERT INTO hub.github_delivery_count (day, outcome, reason, count) VALUES (%s, %s, %s, 1)"
        " ON CONFLICT (day, outcome, reason) DO UPDATE SET count = hub.github_delivery_count.count + 1",
        (now.date(), outcome, reason),
    )


def _item(row: Sequence[Any]) -> dict[str, Any]:
    seq, event, action, epoch, sealed, received = row
    item: dict[str, Any] = {"seq": int(seq), "event": str(event), "received_at": format_time(received)}
    for name, value in (("action", action), ("epoch", epoch), ("sealed", sealed)):
        if value is not None:
            item[name] = value
    return item


FEED_HOOKS = (
    "SELECT h.owner, max(last.received_at) FROM hub.github_hook h LEFT JOIN LATERAL"
    " (SELECT d.received_at FROM hub.github_delivery d WHERE d.hook_id = h.id ORDER BY d.seq DESC LIMIT 1) last ON true"
    " WHERE {where} GROUP BY h.owner ORDER BY h.owner"
)
"""The active hooks' owners with their last delivery: one row of the index `github_delivery_hook` per hook, so a read
of the feed never grows with the deliveries of the past (every device reads it after each hint)."""


def feed(connection: Any, after: int | None, now: datetime, limit: int = FEED_LIMIT) -> dict[str, Any]:
    """`{events, next, more, epoch, hooks}`: the deliveries after `after` (oldest first, at most `limit`; without
    `after` none, only `next`, the current end, so a device that starts reads from now on), `next` the `seq` to ask
    after, `epoch` the platform key's epoch new deliveries are sealed for (`sealed_fields`; absent while none is
    certified, so a device knows whether it can route what comes), and the active hooks' owners with the time of their
    last delivery (`delivered_at`: a runner of before the sealing reads `last_delivery_at` and so never counts an owner
    live against this hub, whose events it cannot route - the hub is updated first, ADR-758 section 6)."""
    top = connection.execute("SELECT COALESCE(max(seq), 0) FROM hub.github_delivery").fetchone()
    newest = connection.execute("SELECT max(epoch) FROM hub.platform_key").fetchone()
    events: list[dict[str, Any]] = []
    if after is not None:
        rows = connection.execute(
            "SELECT seq, event, action, epoch, sealed, received_at FROM hub.github_delivery"
            " WHERE seq > %s ORDER BY seq LIMIT %s",
            (after, limit),
        ).fetchall()
        events = [_item(row) for row in rows]
    following = events[-1]["seq"] if events else (int(top[0]) if after is None else max(after, 0))
    where, params = _active(now)
    hooks = connection.execute(FEED_HOOKS.format(where=where), params).fetchall()
    return {
        "events": events,
        "next": following,
        "more": len(events) == limit,
        **({} if newest is None or newest[0] is None else {"epoch": int(newest[0])}),
        "hooks": [
            {"owner": str(owner), **({} if last is None else {"delivered_at": format_time(last)})}
            for owner, last in hooks
        ],
    }


def hooks(connection: Any, now: datetime) -> tuple[list[dict[str, Any]], bool]:
    """The hooks, newest first, at most `MAX_LISTED`, with their deliveries and their last one (never the secret), and
    whether older ones were left out."""
    rows = connection.execute(
        "SELECT h.id, h.owner, h.created_at, h.retired_at, count(d.seq), max(d.received_at) FROM hub.github_hook h"
        " LEFT JOIN hub.github_delivery d ON d.hook_id = h.id GROUP BY h.id ORDER BY h.created_at DESC, h.id DESC"
        " LIMIT %s",
        (MAX_LISTED + 1,),
    ).fetchall()
    found = []
    for hook_id, owner, created, retired, count, last in rows[:MAX_LISTED]:
        item: dict[str, Any] = {
            "id": str(hook_id),
            "owner": str(owner),
            "created_at": format_time(created),
            "active": retired is None or retired > now,
            "deliveries": int(count),
        }
        if retired is not None:
            item["retired_at"] = format_time(retired)
        if last is not None:
            item["last_delivery_at"] = format_time(last)
        found.append(item)
    return found, len(rows) > MAX_LISTED


@dataclass(frozen=True)
class Measure:
    """The textfile's figures (`agent_hub.storage.textfile`): deliveries by event, refusals by reason (all time), the
    lag of the last `LAG_WINDOW_S` (seconds from the time the payload names to the receipt; the largest and the sum and
    count, so a rate gives the mean) and the failed hand-offs to the pull reader by event (all time)."""

    received: tuple[tuple[str, int], ...]
    refused: tuple[tuple[str, int], ...]
    lag_max: float
    lag_sum: float
    lag_count: int
    handoff_failed: tuple[tuple[str, int], ...] = ()


def measure(connection: Any, now: datetime) -> Measure:
    counted = connection.execute(
        "SELECT outcome, reason, sum(count) FROM hub.github_delivery_count GROUP BY outcome, reason"
        " ORDER BY outcome, reason"
    ).fetchall()
    received = [(reason, total) for outcome, reason, total in counted if outcome == "received"]
    refusals = [(reason, total) for outcome, reason, total in counted if outcome == "refused"]
    failed = [(reason, total) for outcome, reason, total in counted if outcome == HANDOFF_FAILED]
    lag = connection.execute(
        "SELECT COALESCE(max(x), 0), COALESCE(sum(x), 0), count(x) FROM (SELECT GREATEST(EXTRACT(EPOCH FROM"
        " (received_at - sent_at)), 0) AS x FROM hub.github_delivery WHERE sent_at IS NOT NULL AND received_at > %s) l",
        (now - timedelta(seconds=LAG_WINDOW_S),),
    ).fetchone()
    return Measure(
        tuple((str(event), int(count)) for event, count in received),
        tuple((str(reason), int(count)) for reason, count in refusals),
        float(lag[0]),
        float(lag[1]),
        int(lag[2]),
        tuple((str(event), int(count)) for event, count in failed),
    )
