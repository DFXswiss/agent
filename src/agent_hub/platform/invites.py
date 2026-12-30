"""Platform invitations of inviters (03-api.md section 4.2, ADR-005, ADR-026).

A user with the platform role `inviter` (projection `platform_role` of the platform log) creates platform user
invitations for customers: the browser generates the code, sends only `invite_id`, the public invitation key `pk_inv`
and the validity in whole `hours` (the hub sets `expires_at` by its own clock and answers it; the absolute
`expires_at` that clients before sent is still taken), and hands the code to the customer. The hub keeps an `invite`
row (scope `platform`, kind `user`, `created_by` = the inviter, `pk_inv`); registering through it needs a signature
of `sk_inv` (ADR-043), so other inviters, who see the `invite_id` in the listing, cannot take it. A `pk_inv` that is
no Ed25519 public key is `400 params_invalid`. Expiry: in the future and at most 30 days ahead (`03-api.md` section
12). Repeating a create with identical content succeeds again; another invitation with the same ID is
`409 id_conflict`. Inviters list the platform user invitations (newest first, the operator's ones with `created_by`
null) and revoke open ones; a used invitation cannot be revoked (`invite_consumed`). The registration through a
platform invitation (HUB-03) and its use by the private-org genesis (HUB-05) work on the same rows.

ADR-079 §3: while the switch `open_platform_invites` of the platform log is on (projection `platform_policy`), every
user may create platform invitations; such a user without the role lists and revokes only the invitations it created
itself (the invitation stays mandatory: only who may invite changes).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import psycopg

from agent_core.signing import ed25519_public_key_valid
from agent_hub.audit.chain import AuditRow, append_audit
from agent_hub.audit.recorder import unchanged
from agent_hub.config import LIMITS
from agent_hub.crypto.encoding import b64u_decode, format_time, parse_time
from agent_hub.errors import HubError
from agent_hub.events import paging, views

MAX_LISTED = 1000
MAX_HOURS = LIMITS["invite_max_seconds"] // 3600
"""The longest expiry a client may ask for in whole hours (30 days, ADR-005)."""


OPEN_INVITES = "open_platform_invites"
_LISTED = "id, created_by, created_at, expires_at, registered_user, used_at, revoked_at"
"""The columns of an invitation `listing` reads, in this order."""


def holds_role(connection: psycopg.Connection[Any], user: UUID) -> bool:
    """The user holds the platform role `inviter` (granted and not revoked in the platform log)."""
    row = connection.execute(
        "SELECT 1 FROM hub.platform_role WHERE user_id = %s AND role = 'inviter' AND revoked_seq IS NULL", (user,)
    ).fetchone()
    return row is not None


def invites_open(connection: psycopg.Connection[Any]) -> bool:
    """The switch `open_platform_invites` is on (ADR-079)."""
    row = connection.execute('SELECT "on" FROM hub.platform_policy WHERE name = %s', (OPEN_INVITES,)).fetchone()
    return row is not None and bool(row[0])


def require_inviter(connection: psycopg.Connection[Any], user: UUID) -> bool:
    """`403 forbidden` unless the user may invite; True when it sees every invitation (the role), False when only its
    own (the switch)."""
    if holds_role(connection, user):
        return True
    if not invites_open(connection):
        raise HubError("forbidden")
    return False


def _audit(connection: psycopg.Connection[Any], action: str, user: UUID, invite_id: str, now: datetime) -> None:
    append_audit(
        connection,
        AuditRow(
            at=now,
            actor_kind="user",
            actor_id=user,
            action=action,
            result="ok",
            target_kind="invite",
            target_id=invite_id,
            detail={"invite_id": invite_id, "kind": "user"},
        ),
    )


@dataclass(frozen=True)
class Created:
    """The answer of a create: whether the invitation is new (False: an identical repeat) and its stored expiry."""

    new: bool
    expires_at: str


def create(
    connection: psycopg.Connection[Any],
    user: UUID,
    invite_id: str,
    *,
    pk_inv: str,
    expires_text: str | None = None,
    hours: int | None = None,
    now: datetime,
) -> Created:
    """Create a platform user invitation; the expiry is `now + hours` by the hub's clock, or `expires_text` as clients
    before the hub set it sent it (exactly one of them, `400 request_invalid` with the pointer `/hours` otherwise). An
    identical repeat answers the stored expiry again (`new` False): for `hours` the same span from the stored creation
    time."""
    if (hours is None) == (expires_text is None):
        raise HubError("request_invalid", detail={"pointers": ["/hours"]})
    require_inviter(connection, user)
    expires = now + timedelta(hours=hours) if hours is not None else parse_time(cast(str, expires_text))
    if not now < expires <= now + timedelta(seconds=LIMITS["invite_max_seconds"]):
        raise HubError("request_invalid", detail={"pointers": ["/expires_at"]})
    key = b64u_decode(pk_inv, 32)
    if not ed25519_public_key_valid(key):
        raise HubError("params_invalid", detail={"pointers": ["/pk_inv"]})
    existing = connection.execute(
        "SELECT scope, kind, created_by, created_at, expires_at, pk_inv FROM hub.invite WHERE id = %s FOR UPDATE",
        (invite_id,),
    ).fetchone()
    if existing is not None:
        scope, kind, created_by, created_at, stored_expires, stored_key = existing
        expected = created_at + timedelta(hours=hours) if hours is not None else expires
        if (scope, kind, created_by, stored_expires, stored_key and bytes(stored_key)) != (
            "platform",
            "user",
            user,
            expected,
            key,
        ):
            raise HubError("id_conflict")
        unchanged()
        return Created(False, format_time(stored_expires))
    connection.execute(
        "INSERT INTO hub.invite (id, scope, kind, created_by, created_at, expires_at, pk_inv)"
        " VALUES (%s, 'platform', 'user', %s, %s, %s, %s)",
        (invite_id, user, now, expires, key),
    )
    _audit(connection, "invite.create", user, invite_id, now)
    return Created(True, format_time(expires))


def state_of(used_at: datetime | None, revoked_at: datetime | None, expires_at: datetime, now: datetime) -> str:
    """`used`, `revoked`, `expired` or `open` (in this order of precedence)."""
    if used_at is not None:
        return "used"
    if revoked_at is not None:
        return "revoked"
    if expires_at <= now:
        return "expired"
    return "open"


def _time(value: datetime | None) -> str | None:
    return None if value is None else format_time(value)


def source(every: bool) -> views.Source:
    """The invitations `listing` reads: `every` one, a range of the index `invite_platform_order`, or those of `user`
    alone, one of `invite_platform_by_order`. Both hold the whole order, the ID with it, so a page reads its rows and no
    other, however many were made at the same moment. Only the first one states `created_at > '-infinity'`, true of
    every row and the predicate of its index: so no plan looks for one user's invitations among those of everybody.
    The indexes of the time alone stay for the previous hub code; no plan here takes them (`views.PINNED`)."""
    whose = "created_at > '-infinity'" if every else "created_by = %(user)s"
    return views.Source(
        table="hub.invite",
        columns=_LISTED,
        where=f"scope = 'platform' AND kind = 'user' AND {whose}",
        at="created_at",
        keys=("id",),
        searched=("id",),
        # the ID ties in byte order, whatever the database's collation (as `contexts.store` orders its tags)
        collate=' COLLATE "C"',
    )


def listing(
    connection: psycopg.Connection[Any],
    user: UUID,
    now: datetime,
    window: paging.Window,
    asked: views.View = views.PLAIN,
) -> dict[str, Any]:
    """The platform user invitations, newest first (`created_at DESC, id DESC`): at most `MAX_LISTED` (`truncated:
    true` when cut), or one page of `window` with `next_before` (`agent_hub.events.paging`, ADR-086 section 2) and,
    without a search, the bounded `total` (`agent_hub.events.tally`); a user without the role sees, searches and counts
    only its own. A page takes the order and a search in the ID (`agent_hub.events.views`; `asked` made `window`)."""
    page = views.read(connection, source(require_inviter(connection, user)), {"user": user}, window, asked)
    invites = [
        {
            "invite_id": invite_id,
            "kind": "user",
            "state": state_of(used_at, revoked_at, expires_at, now),
            "created_by": None if created_by is None else str(created_by),
            "created_at": format_time(created_at),
            "expires_at": format_time(expires_at),
            "registered": registered_user is not None,
            "used_at": _time(used_at),
            "revoked_at": _time(revoked_at),
        }
        for invite_id, created_by, created_at, expires_at, registered_user, used_at, revoked_at in page.rows
    ]
    return {"invites": invites, **window.extra(page.last), **page.fields}


def revoke(connection: psycopg.Connection[Any], user: UUID, invite_id: str, now: datetime) -> None:
    """Revoke a platform user invitation (`404 not_found` for others and, without the role, for another user's;
    repeating is a no-op)."""
    every = require_inviter(connection, user)
    row = connection.execute(
        "SELECT used_at, revoked_at FROM hub.invite WHERE id = %s AND scope = 'platform' AND kind = 'user'"
        " AND (%s OR created_by = %s) FOR UPDATE",
        (invite_id, every, user),
    ).fetchone()
    if row is None:
        raise HubError("not_found")
    used_at, revoked_at = row
    if used_at is not None:
        raise HubError("invite_consumed")
    if revoked_at is not None:
        unchanged()
        return
    connection.execute("UPDATE hub.invite SET revoked_at = %s, package_ct = NULL WHERE id = %s", (now, invite_id))
    _audit(connection, "invite.revoke", user, invite_id, now)
