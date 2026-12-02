"""The push key and the push subscriptions in the hub database (migration 0064).

- `key`: the hub's VAPID key pair; the first call creates it (`INSERT ... ON CONFLICT DO NOTHING`, so two hub processes
  that start at once keep one pair) and every later call reads it.
- `save`: stores a browser's subscription for a user, keyed by its endpoint: the same endpoint again updates keys and
  language (and moves the row to the user now signed in on that browser) and keeps the ID; at most `PER_USER`
  subscriptions per user, a new one beyond that replaces the oldest.
- `rows_for` / `remove`: the list of a user's subscriptions (never the endpoint itself: it is the address anybody could
  send to) and the removal of one of them.
- `targets`, `used`, `gone`: what the sender reads and writes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from agent_hub.crypto.encoding import format_time
from agent_hub.crypto.ids import uuid7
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
    """Store `subscription` for `user` (module docstring); `(ID, created)`."""
    found = connection.execute(
        "SELECT id FROM hub.push_subscription WHERE endpoint = %s FOR UPDATE", (subscription.endpoint,)
    ).fetchone()
    if found is not None:
        connection.execute(
            "UPDATE hub.push_subscription SET user_id = %s, service = %s, p256dh = %s, auth = %s, lang = %s,"
            " updated_at = GREATEST(created_at, %s) WHERE id = %s",
            (user, subscription.service, subscription.p256dh, subscription.auth, lang, now, found[0]),
        )
        return found[0], False
    connection.execute(
        "DELETE FROM hub.push_subscription WHERE id IN (SELECT id FROM hub.push_subscription WHERE user_id = %s"
        " ORDER BY created_at DESC, id DESC OFFSET %s)",
        (user, PER_USER - 1),
    )
    subscription_id = UUID(uuid7(int(now.timestamp() * 1000)))
    connection.execute(
        "INSERT INTO hub.push_subscription (id, user_id, endpoint, service, p256dh, auth, lang, created_at, updated_at)"
        " VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
        (
            subscription_id,
            user,
            subscription.endpoint,
            subscription.service,
            subscription.p256dh,
            subscription.auth,
            lang,
            now,
            now,
        ),
    )
    return subscription_id, True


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


def used(connection: Any, subscription_id: UUID, now: datetime) -> None:
    """The push service accepted a message for the subscription."""
    connection.execute("UPDATE hub.push_subscription SET last_used_at = %s WHERE id = %s", (now, subscription_id))


def gone(connection: Any, subscription_id: UUID, endpoint: str) -> None:
    """The push service no longer knows the subscription (404 or 410): delete it unless a browser stored it anew."""
    connection.execute("DELETE FROM hub.push_subscription WHERE id = %s AND endpoint = %s", (subscription_id, endpoint))
