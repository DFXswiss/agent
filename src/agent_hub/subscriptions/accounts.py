"""The provider's account behind a subscription record of either program and the duplicates it reveals (HOT-39, ADR-081
section 8).

The hub never sees a token; the agent tool that uploads a login and the device that measures a subscription name its
account as `account_ref` (`agent_runner.quota.account`). `hub.subscription_account` keeps the newest naming per record
(`account_ref` None when a write named none; for a measurement the newer `seen_at` wins, so a late reading of a
replaced token does not name the old account again).
A measurement that names the account an upload named already leaves that naming as it is (`same`).
An upload replaces the stored naming also when its `seen_at` is ahead of the hub's time (`UPLOADED`).

Every function names the subscription `kind` it is about (`agent_hub.subscriptions.shared.KINDS`): both programs follow
the same rules (owner order of 2026-12-27), and an account is compared with records of its own kind alone.

An account is **an organization's subscription for a user** when a subscription record of the kind (of any owner, but
a person's primary one) names it and the plaintext mirror of its use (`hub.subscription_use`) lists an organization the
user and the record's owner are both active members of - the membership condition of the one rule of list and placement
(`agent_hub.subscriptions.shared.OWNER_IN_ORG`, ADR-788): a record the rule does not release for the user's
organizations never serves the user's sessions, so it never makes the user's own subscription a duplicate.
An own subscription (the user's primary record) of such an account is a **duplicate**: it would come first in the
selection (ADR-081 section 3) and spend the same quota twice.

Such a naming counts only while it belongs to the record's current version (`NAMED_NOW`): the hub does not see whether
a sealed record still holds a login, and a record that was logged out keeps its use and the name of its former account,
which no device measures any more. So it blocks nobody's own login of that account, whichever program it is of. After a
write that may have changed the login the record counts again with the next measurement of the new version, which the
device takes at once; from an older runner, which does not name the copy it read, with the next one at least `SETTLED`
later. That wait is one of the records above alone, of either program: a person's primary record knows none, and there
the naming of its upload stays (`NAME`). Until then an own login stored before is no duplicate either. A renewal by a
device, a transfer (`login_renewed`) and a key rotation (`logins_kept`) keep the login and carry the naming on.

- `refuse_duplicate(connection, user, ref, kind)`: `409 subscription_duplicate_account` when `ref` is an organization's
  subscription for the user (the upload of `PUT /v1/me/credentials/{kind}`).
- `uploaded(connection, owner, ref, now, kind)`: the naming of the user's primary record after such an upload (None: the
  client named no account).
- `measured(connection, owner, subscription, ref, at, kind, read)`: the naming of a measuring device
  (`quota.account_ref`, `quota.read_copy`): the record `subscription` of the owner, or the owner's primary record when
  it is None; a record that is gone or is not the copy the device read any more is left alone (`NAME`).
- `duplicate_owners(connection, owners, kind)`: the owners among `owners` (all owners when None) whose primary record is
  a duplicate.
- `substitutes(owner, kind)`: the records that make the owner's own one a duplicate. Whoever gives a session its access
  skips a duplicate only for one of them that serves the session's organization, that is verified and that the
  session's device opens (`agent_hub.subscriptions.opening`).
- `same(connection, owner, ref, kind)`: an upload of the owner's primary record is a login of the account its current
  version was named with - the upload of that version named `ref` and no measurement of another account replaced
  the naming since; never for an upload that names no account, and never by a measured naming alone. A new version
  of such a login keeps the `exhausted` marks of the
  own subscription (`agent_hub.models.occasions.new_version`).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.db import kept
from agent_hub.db.kept import Read
from agent_hub.errors import HubError
from agent_hub.subscriptions.shared import OWNER_IN_ORG, RELEASABLE, walk_kinds

Connection = psycopg.Connection[Any]
DUPLICATE = "subscription_duplicate_account"
FIRST = walk_kinds()[0]
"""The kind a caller means that names none: the one the walk of the access decision reads."""

SETTLED = "interval '1 minute'"
"""How long after a new version of a record that can be an organization's subscription (`RELEASABLE`, of either kind) a
reading that does not name the copy it read (an older runner) may still come from the token of the former one: a device
reads the changed record at its next pass, every 30 seconds. Such a reading names no account of the new version
(`NAME`). A first version has no former token, and a person's primary record is no organization's subscription: a
reading of either counts at once."""
NAMED_NOW = "(hc.version = 1 OR h.seen_at >= hc.updated_at)"
"""SQL over a naming `h` of the record `hc`: it names the login of the record's current version. A first version was
never logged out, so every naming is of its login, also one by a device whose clock is behind the hub's."""

# a subscription of the kind naming the account that the one rule releases for an organization of the user (module
# docstring): its mirrored use lists an organization the user and its owner are both active members of. A primary record
# is an organization's here (`RELEASABLE`).
# The owner's own ID in the use of a person's record is the use for the own sessions (`shared.own_used`), no
# organization
_SHARED_ORGS = (
    " FROM jsonb_array_elements_text(u.orgs) o(value) WHERE "
    "NOT (hc.owner_kind = 'user' AND o.value = hc.owner_id::text) AND "
    + OWNER_IN_ORG.format(owner="{user}", org="o.value")
    + " AND "
    + OWNER_IN_ORG.format(owner="hc.owner_id", org="o.value")
)
"""SQL over a use `u` of the record `hc`: the organizations it names that `{user}` and the record's owner are both
active members of."""
_HOLDING = (
    " FROM hub.subscription_account h"
    " JOIN hub.credential hc ON hc.id = h.credential_id AND hc.kind = %(kind)s AND "
    + RELEASABLE.format(c="hc")
    + " JOIN hub.subscription_use u ON u.credential_id = h.credential_id"
    " WHERE h.account_ref = {ref} AND " + NAMED_NOW + " AND EXISTS (SELECT 1" + _SHARED_ORGS + ")"
)
HOLDS = f"SELECT EXISTS (SELECT 1{_HOLDING.format(ref='%(ref)s', user='%(user)s')})"
DUPLICATES = (
    "SELECT p.owner_id FROM hub.subscription_account p"
    " JOIN hub.credential c ON c.id = p.credential_id AND c.kind = %(kind)s AND c.is_primary AND c.owner_kind = 'user'"
    " WHERE p.account_ref IS NOT NULL AND (%(owners)s::uuid[] IS NULL OR p.owner_id = ANY(%(owners)s::uuid[]))"
    f" AND EXISTS (SELECT 1{_HOLDING.format(ref='p.account_ref', user='p.owner_id')}) ORDER BY p.owner_id"
)
SUBSTITUTES = (
    "SELECT s.id, s.owner_id, s.owner_kind, s.is_primary, s.orgs FROM hub.subscription_account p"
    " JOIN hub.credential c ON c.id = p.credential_id AND c.kind = %(kind)s AND c.is_primary AND c.owner_kind = 'user'"
    " CROSS JOIN LATERAL (SELECT hc.id, hc.owner_id, hc.owner_kind, hc.is_primary,"
    f" ARRAY(SELECT o.value{_SHARED_ORGS.format(user='p.owner_id')} ORDER BY o.value) AS orgs"
    f"{_HOLDING.format(ref='p.account_ref', user='p.owner_id')}) s"
    " WHERE p.account_ref IS NOT NULL AND p.owner_id = %(owner)s ORDER BY s.id"
)
"""The records that make the owner's primary one a duplicate (`DUPLICATES`), each with its owner, that one's kind,
its primary mark and the organizations whose sessions it serves by name (`substitutes`)."""
NAME = (
    "INSERT INTO hub.subscription_account (credential_id, owner_id, account_ref, seen_at, source)"
    " SELECT c.id, c.owner_id, %(ref)s,"
    " CASE WHEN %(read)s::bytea IS NULL THEN %(at)s::timestamptz ELSE c.updated_at END, %(source)s"
    " FROM hub.credential c WHERE c.owner_id = %(owner)s AND c.kind = %(kind)s"
    " AND ((%(id)s::uuid IS NULL AND c.is_primary) OR c.id = %(id)s::uuid)"
    " AND CASE WHEN %(read)s::bytea IS NULL"
    f" THEN c.version = 1 OR NOT {RELEASABLE.format(c='c')} OR %(at)s::timestamptz >= c.updated_at + {SETTLED}"
    " ELSE c.sig = %(read)s::bytea END FOR SHARE OF c"
    " ON CONFLICT (credential_id) DO UPDATE SET account_ref = EXCLUDED.account_ref, seen_at = EXCLUDED.seen_at,"
    " source = EXCLUDED.source"
    " WHERE (%(read)s::bytea IS NOT NULL OR hub.subscription_account.seen_at <= EXCLUDED.seen_at)"
    " AND NOT (hub.subscription_account.source = 'upload'"
    " AND hub.subscription_account.account_ref IS NOT DISTINCT FROM EXCLUDED.account_ref"
    " AND EXISTS (SELECT 1 FROM hub.credential own WHERE own.id = EXCLUDED.credential_id"
    f" AND NOT {RELEASABLE.format(c='own')}))"
)
"""A measurement that names the account an upload named already leaves that naming as it is while the record is a
person's primary one (`same` reads it); one that names another account replaces it, the newer time winning. A primary
record that moved to an organization is named by its measurements as every other one (`NAMED_NOW`).
A reading that names the copy it read (`quota.read_copy`) counts for exactly that copy, whatever its device's clock
says: every stored version has a signature of its own, also the first one of a login removed and stored again. One of
another copy names nothing, and `seen_at` is the hub's time of the version, so the naming ends with the next write that
may change the login. Of a reading without a copy (an older runner) only the device's time is known: for a record that
can be an organization's subscription it names nothing within `SETTLED` of a new version; the newer one wins.
The record is held for share, so a reading beside a write of the record waits for it and is judged by the copy it left.
The record's row comes before its naming's row, here and in every write (`hold`). One deletion takes them the other way
round: that of an unfinished registration (`agent_hub.auth.jobs.USER_ROWS`), which removes the namings of the user
first and the records after them."""


def org_holds(connection: Connection, user: UUID, ref: str, kind: str = FIRST) -> bool:
    """`ref` is an organization's subscription of `kind` for the user (module docstring)."""
    row = connection.execute(HOLDS, {"ref": ref, "user": user, "kind": kind}).fetchone()
    return bool(row is not None and row[0])


def refuse_duplicate(connection: Connection, user: UUID, ref: str | None, kind: str = FIRST) -> None:
    """`409 subscription_duplicate_account` when the uploaded login is an organization's subscription for the user."""
    if ref is not None and org_holds(connection, user, ref, kind):
        raise HubError(DUPLICATE)


def _name(connection: Connection, owner: UUID, record: UUID | None, **naming: object) -> None:
    connection.execute(NAME, {"owner": owner, "id": record, **naming})


UPLOADED = (
    "INSERT INTO hub.subscription_account (credential_id, owner_id, account_ref, seen_at, source)"
    " SELECT c.id, c.owner_id, %(ref)s, %(at)s, 'upload' FROM hub.credential c"
    " WHERE c.owner_id = %(owner)s AND c.kind = %(kind)s AND c.is_primary"
    " ON CONFLICT (credential_id) DO UPDATE SET account_ref = EXCLUDED.account_ref,"
    " seen_at = EXCLUDED.seen_at, source = EXCLUDED.source"
)
"""The upload names the version it writes with the hub's time of that write, also over a reading whose device time
is ahead of the hub's: `same` compares it with the hub's time of the next write only, never with a device's."""


def uploaded(connection: Connection, owner: UUID, ref: str | None, now: datetime, kind: str = FIRST) -> None:
    """The naming of the owner's primary record by its upload (module docstring, `UPLOADED`)."""
    connection.execute(UPLOADED, {"owner": owner, "ref": ref, "at": now, "kind": kind})


def hold(connection: Connection, owner: UUID, kind: str = FIRST) -> None:
    """Lock the owner's primary record before an upload reads or keeps its naming (`same`, `login_kept`): a measurement
    takes the record's row first and the naming's row second (`NAME`). The caller holds the owner's lock."""
    connection.execute(
        "SELECT 1 FROM hub.credential WHERE owner_id = %s AND kind = %s AND is_primary FOR UPDATE", (owner, kind)
    )


KEPT = (
    "UPDATE hub.subscription_account p SET seen_at = GREATEST(p.seen_at, %s) FROM hub.credential c"
    " WHERE c.id = p.credential_id AND c.owner_id = %s AND c.kind = %s AND c.is_primary"
    " AND p.source = 'upload' AND p.seen_at >= c.updated_at"
)
"""The naming of the current version of the owner's primary record goes on for its next version (`login_kept`)."""


def login_kept(connection: Connection, owner: UUID, now: datetime, kind: str = FIRST) -> None:
    """Before a write that leaves the login alone and names no account (`same_login`): the account the upload of the
    current version named stays the one of the next version, so `same` still knows it."""
    connection.execute(KEPT, (now, owner, kind))


def login_renewed(connection: Connection, record: UUID, *, version: int, stored_at: datetime, now: datetime) -> None:
    """After a write of the record with the same login (a device's renewal or re-seal, a transfer): the account named
    for the replaced version, `version` of `stored_at`, is the one of the new version as well (`NAMED_NOW`). A naming
    that was of an older version stays one. It takes the naming's row after the write's audit rows, as an outbox push
    does."""
    connection.execute(
        "UPDATE hub.subscription_account SET seen_at = GREATEST(seen_at, %s)"
        " WHERE credential_id = %s AND (%s OR seen_at >= %s)",
        (now, record, version == 1, stored_at),
    )


def named_now(connection: Connection, owner: UUID) -> list[UUID]:
    """The owner's records whose account is named for their current version (`NAMED_NOW`), but a person's primary one,
    whose upload naming a rotation keeps by itself (`agent_hub.credentials.records._NAMED_SINCE`). Read before a key
    rotation writes the records, for `logins_kept`; it locks nothing."""
    rows = connection.execute(
        "SELECT hc.id FROM hub.credential hc JOIN hub.subscription_account h ON h.credential_id = hc.id"
        f" WHERE hc.owner_id = %s AND {RELEASABLE.format(c='hc')} AND {NAMED_NOW}",
        (owner,),
    )
    return [UUID(str(row[0])) for row in rows]


def logins_kept(connection: Connection, named: Collection[UUID], now: datetime) -> None:
    """`login_renewed` for the records of a key rotation at once: it seals the same logins again, so the accounts
    `named_now` found before it stay those of the new versions. After the rotation's audit row, as there."""
    if named:
        connection.execute(
            "UPDATE hub.subscription_account SET seen_at = GREATEST(seen_at, %s) WHERE credential_id = ANY(%s::uuid[])",
            (now, [str(record) for record in named]),
        )


def measured(
    connection: Connection,
    owner: UUID,
    subscription: UUID | None,
    ref: str,
    at: datetime,
    *,
    kind: str = FIRST,
    read: bytes | None = None,
) -> None:
    """The naming of a record by the device that measured it (module docstring); `read`: the signature of the
    record it read, None for an older runner, which names none."""
    _name(connection, owner, subscription, ref=ref, at=at, source="measured", kind=kind, read=read)


SAME = (
    "SELECT 1 FROM hub.subscription_account p"
    " JOIN hub.credential c ON c.id = p.credential_id AND c.kind = %s AND c.is_primary"
    " WHERE p.owner_id = %s AND p.account_ref = %s AND p.source = 'upload' AND p.seen_at >= c.updated_at"
    " FOR UPDATE OF p"
)
"""The upload of the owner's primary record's current version named the account: both times are the hub's (`UPLOADED`,
kept current by a rotation, `agent_hub.credentials.records._NAMED_SINCE`). A measured naming carries a device's time,
which cannot be compared with the hub's write, so it never makes a login the same account. The naming row stays locked
until the upload commits: a measurement of another account waits for it, or commits first and makes this read find
nothing (`NAME` locks the row too), so the upload never keeps the marks on a naming a measurement replaced since. The
upload holds the record before it (`hold`). Both rows are taken before the write's audit rows, the reverse of an outbox
push; the route runs a deadlock victim once more."""


def same(connection: Connection, owner: UUID, ref: str | None, kind: str = FIRST) -> bool:
    """The upload naming `ref` is a login of the account the primary record's current version holds (module
    docstring); read before the upload is written."""
    return ref is not None and connection.execute(SAME, (kind, owner, ref)).fetchone() is not None


def duplicates_read(owners: Iterable[UUID] | None = None, kind: str = FIRST) -> Read:
    """The read of `duplicate_owners`."""
    asked = None if owners is None else [str(owner) for owner in owners]
    return Read(DUPLICATES, {"owners": asked, "kind": kind})


def duplicate_owners(connection: Connection, owners: Iterable[UUID] | None = None, kind: str = FIRST) -> list[UUID]:
    """The owners whose primary record of `kind` is a duplicate, sorted (module docstring)."""
    return [UUID(str(row[0])) for row in kept.rows(connection, duplicates_read(owners, kind))]


def substitutes(owner: UUID, kind: str = FIRST) -> Read:
    """The read of the records that make the owner's own subscription of `kind` a duplicate (module docstring): none
    for one that is no duplicate."""
    return Read(SUBSTITUTES, {"owner": owner, "kind": kind})
