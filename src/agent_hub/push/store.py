"""The push key and the push subscriptions in the hub database (migration 0067).

- `key`: the hub's VAPID key pair; the first call creates it (`INSERT ... ON CONFLICT DO NOTHING`, so two hub processes
  that start at once keep one pair) and every later call reads it.
- `save`: stores a browser's subscription for a user, keyed by its endpoint: the same endpoint again updates keys and
  language (and moves the row to the user now signed in on that browser) and keeps the ID; at most `PER_USER`
  subscriptions per user, beyond that the one stored least recently gives way.
- `rows_for` / `remove`: the list of a user's subscriptions (never the endpoint itself: it is the address anybody could
  send to) and the removal of one of them.
- `targets`, `used`, `gone`: what the sender reads and writes.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
from agent_hub.db.arrays import uuid_array
from agent_hub.push import webpush

PER_USER = 20
"""The most push subscriptions of one user (one per installed app or browser)."""


def key(connection: Any, now: datetime) -> tuple[bytes, bytes]:
    """The hub's push key pair `(private scalar, public point)`, created on first use."""
    found = connection.execute("SELECT private_key, public_key FROM hub.push_key WHERE id = 1").fetchone()
    if found is not None:
        return bytes(found[0]), bytes(found[1])
    private, public = webpush.new_key()
    connection.execute(
        "INSERT INTO hub.push_key (id, private_key, public_key, created_at) VALUES (1, %s, %s, %s)"
        " ON CONFLICT (id) DO NOTHING",
        (private, public, now),
    )
    stored = connection.execute("SELECT private_key, public_key FROM hub.push_key WHERE id = 1").fetchone()
    return bytes(stored[0]), bytes(stored[1])


def save(
    connection: Any, user: UUID, subscription: webpush.Subscription, lang: str, now: datetime
) -> tuple[UUID, bool]:
    """Store `subscription` for `user` (module docstring); `(ID, created)` - created: the row is new for this user (a
    new endpoint, or a browser that moved here from another user). One statement for a new and a known endpoint, so
    two windows that post the same new subscription at once both succeed; then the user's rows beyond `PER_USER` give
    way, those stored least recently first (also when a browser moved to this user)."""
    stored = connection.execute(
        "WITH previous AS (SELECT user_id FROM hub.push_subscription WHERE endpoint = %(endpoint)s)"
        " INSERT INTO hub.push_subscription"
        " (id, user_id, endpoint, service, p256dh, auth, lang, created_at, updated_at)"
        " VALUES (%(id)s, %(user)s, %(endpoint)s, %(service)s, %(p256dh)s, %(auth)s, %(lang)s, %(now)s, %(now)s)"
        " ON CONFLICT (endpoint) DO UPDATE SET user_id = EXCLUDED.user_id, service = EXCLUDED.service,"
        " p256dh = EXCLUDED.p256dh, auth = EXCLUDED.auth, lang = EXCLUDED.lang,"
        " updated_at = GREATEST(hub.push_subscription.created_at, EXCLUDED.updated_at)"
        " RETURNING id, (xmax = 0 OR (SELECT user_id FROM previous) IS DISTINCT FROM %(user)s)",
        {
            "id": UUID(uuid7(int(now.timestamp() * 1000))),
            "user": user,
            "endpoint": subscription.endpoint,
            "service": subscription.service,
            "p256dh": subscription.p256dh,
            "auth": subscription.auth,
            "lang": lang,
            "now": now,
        },
    ).fetchone()
    connection.execute(
        "DELETE FROM hub.push_subscription WHERE id IN (SELECT id FROM hub.push_subscription WHERE user_id = %s"
        " ORDER BY updated_at DESC, id DESC OFFSET %s)",
        (user, PER_USER),
    )
    return stored[0], bool(stored[1])


def rows_for(connection: Any, user: UUID) -> list[dict[str, Any]]:
    """The `push_subscription_row` of every subscription of `user`, oldest first."""
    found = connection.execute(
        "SELECT id, service, created_at, last_used_at, endpoint FROM hub.push_subscription WHERE user_id = %s"
        " ORDER BY created_at, id",
        (user,),
    ).fetchall()
    return [
        {
            "subscription_id": str(row[0]),
            "service": row[1],
            "created_at": format_time(row[2]),
            "last_used_at": None if row[3] is None else format_time(row[3]),
            "endpoint_sha256": webpush.endpoint_digest(row[4]),
        }
        for row in found
    ]


def short_for(
    connection: Any, user: UUID, limit: int, endpoint_sha256: str | None, *, oldest: bool = False
) -> dict[str, Any]:
    """`GET /v1/me/push-subscriptions` with `limit`: the newest `limit` rows of the user, newest first, or with `oldest`
    the oldest ones, oldest first; the total of the user's subscriptions and `own`, the row of the browser whose
    endpoint has the digest `endpoint_sha256` (null without it or without such a row): the caller's own row may lie
    behind the shown ones. A user holds at most `PER_USER` rows, so they are read once and the digest is compared here,
    as `rows_for` makes it."""
    rows = rows_for(connection, user)
    if not oldest:
        rows.reverse()
    own = next((row for row in rows if row["endpoint_sha256"] == endpoint_sha256), None)
    return {"subscriptions": rows[:limit], "total": len(rows), "own": own}


def remove(connection: Any, user: UUID, subscription_id: UUID) -> str | None:
    """Delete one subscription of `user`; its service, None when there was none (a foreign or unknown ID)."""
    deleted = connection.execute(
        "DELETE FROM hub.push_subscription WHERE id = %s AND user_id = %s RETURNING service", (subscription_id, user)
    ).fetchone()
    return None if deleted is None else str(deleted[0])


@dataclass(frozen=True)
class Target:
    """One subscription to send to."""

    id: UUID
    user_id: UUID
    endpoint: str
    p256dh: bytes
    auth: bytes
    lang: str


def targets(connection: Any, users: list[UUID]) -> list[Target]:
    """Every subscription of `users`."""
    found = connection.execute(
        "SELECT id, user_id, endpoint, p256dh, auth, lang FROM hub.push_subscription WHERE user_id = ANY(%s::uuid[])"
        " ORDER BY user_id, created_at, id",
        (sorted({str(user) for user in users}),),
    ).fetchall()
    return [Target(row[0], row[1], row[2], bytes(row[3]), bytes(row[4]), row[5]) for row in found]


def unread(connection: Any, user: UUID) -> int:
    """The user's unread organization notifications (the app badge; `unread_notifications` of `GET /v1/me`)."""
    found = connection.execute(
        "SELECT count(*) FROM hub.notification WHERE recipient_id = %s AND read_at IS NULL AND org_id IS NOT NULL",
        (user,),
    ).fetchone()
    return int(found[0])


def counted(connection: Any, user: UUID) -> tuple[int, int]:
    """`unread`, and when it was counted: microseconds of the database's clock at the start of the transaction, which is
    before the count reads anything. Every change of the count is followed by one counted in a transaction that began
    after its commit, so of two counts the one with the later time is right, in whatever order they arrive. Call it in
    a transaction that has changed nothing."""
    found = connection.execute(
        "SELECT count(*), (extract(epoch FROM transaction_timestamp()) * 1000000)::bigint FROM hub.notification"
        " WHERE recipient_id = %s AND read_at IS NULL AND org_id IS NOT NULL",
        (user,),
    ).fetchone()
    return int(found[0]), int(found[1])


def counted_of(connection: Any, users: Iterable[UUID]) -> dict[UUID, tuple[int, int]]:
    """`counted` of many users, in one statement however many they are; none without a user."""
    wanted = set(users)
    if not wanted:
        return {}
    rows = connection.execute(
        "SELECT u.id, c.unread, (extract(epoch FROM transaction_timestamp()) * 1000000)::bigint"
        " FROM unnest(%s::uuid[]) AS u(id) CROSS JOIN LATERAL (SELECT count(*) AS unread FROM hub.notification"
        " WHERE recipient_id = u.id AND read_at IS NULL AND org_id IS NOT NULL) c",
        (uuid_array(wanted),),
    ).fetchall()
    return {user: (int(unread), int(at)) for user, unread, at in rows}


def used(connection: Any, subscription_id: UUID, now: datetime) -> None:
    """The push service accepted a message for the subscription."""
    connection.execute("UPDATE hub.push_subscription SET last_used_at = %s WHERE id = %s", (now, subscription_id))


def gone(connection: Any, subscription_id: UUID, endpoint: str) -> None:
    """The push service no longer knows the subscription (404 or 410): delete it unless a browser stored it anew."""
    connection.execute("DELETE FROM hub.push_subscription WHERE id = %s AND endpoint = %s", (subscription_id, endpoint))
