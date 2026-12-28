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

An account is **an organization's subscription for a user** when a subscription record of the kind (of any owner) names
it and the plaintext mirror of its use (`hub.subscription_use`) lists an organization the user and the record's owner
are both active members of - the membership condition of the one rule of list and placement
(`agent_hub.subscriptions.shared.OWNER_IN_ORG`, ADR-788): a record the rule does not release for the user's
organizations never serves the user's sessions, so it never makes the user's own subscription a duplicate.
An own subscription (a record that serves the user's own sessions, `hub.subscription_own_use`) of the account of
**another** such record is a **duplicate**: it would come first in the selection (ADR-081 section 3) and spend the same
quota twice. A record that has both uses is no duplicate of itself.

Such a naming counts only while it belongs to the record's current version (`NAMED_NOW`): the hub does not see whether
a sealed record still holds a login, and a record that was logged out keeps its use and the name of its former account,
which no device measures any more. So it blocks nobody's own login of that account, whichever program it is of. After a
write that may have changed the login the record counts again with the next measurement at least `SETTLED` later,
normally within a quarter of an hour; a renewal by a device keeps the login and carries the naming on (`login_renewed`).

- `refuse_duplicate(connection, user, ref, kind=...)`: `409 subscription_duplicate_account` when `ref` is an
  organization's subscription for the user (the upload of `PUT /v1/me/credentials/{kind}`).
- `uploaded(connection, owner, ref, now, kind=...)`: the naming of the uploaded record after such an upload (None: the
  client named no account).
- `measured(connection, owner, subscription, ref, at, kind=...)`: the naming of a measuring device
  (`quota.account_ref`) of the owner's record `subscription`; a record that is gone is left alone.
- `duplicate_records(connection, owners, kind)`: the own subscriptions of the persons `owners` (of all when None) that
  are duplicates; `duplicate_owners`: the owners whose record a form without an ID means is one.
- `same(connection, owner, ref, kind=...)`: an upload is a login of the account its current
  version was named with - the upload of that version named `ref` and no measurement of another account replaced
  the naming since; never for an upload that names no account, and never by a measured naming alone. A new version
  of such a login keeps the `exhausted` marks of the
  record (`agent_hub.models.occasions.new_version`).

Where a function takes a `record`, None means the one a form without an ID means
(`agent_hub.subscriptions.ownuse.unnamed`).
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.db import kept
from agent_hub.db.kept import Read
from agent_hub.errors import HubError
from agent_hub.subscriptions.shared import OWNER_IN_ORG, walk_kinds

Connection = psycopg.Connection[Any]
DUPLICATE = "subscription_duplicate_account"
FIRST = walk_kinds()[0]
"""The kind a caller means that names none: the one the walk of the access decision reads."""

SETTLED = "interval '1 minute'"
"""How long after a new version of a record a reading may still come from the token of the former one: a device reads
the changed record at its next pass, every 30 seconds. Such a reading names no account of the new version (`NAME`)."""
NAMED_NOW = "(hc.version = 1 OR h.seen_at >= hc.updated_at)"
"""SQL over a naming `h` of the record `hc`: it names the login of the record's current version. A first version was
never logged out, so every naming is of its login, also one by a device whose clock is behind the hub's."""
SHARED = "(c.owner_kind = 'org' OR EXISTS (SELECT 1 FROM hub.subscription_use cu WHERE cu.credential_id = c.id))"
"""SQL over a record `c`: it can be an organization's subscription for somebody - an organization owns it, or its owner
released it. One probe of a primary key."""

# a subscription of the kind naming the account that the one rule releases for an organization of the user (module
# docstring): its mirrored use lists an organization the user and its owner are both active members of
_ORG_HOLDS = (
    "SELECT 1 FROM hub.subscription_account h"
    " JOIN hub.credential hc ON hc.id = h.credential_id AND hc.kind = %(kind)s"
    " JOIN hub.subscription_use u ON u.credential_id = h.credential_id"
    " WHERE h.account_ref = {ref} AND h.credential_id IS DISTINCT FROM {record} AND "
    + NAMED_NOW
    + " AND EXISTS (SELECT 1 FROM jsonb_array_elements_text(u.orgs) o(value) WHERE "
    + OWNER_IN_ORG.format(owner="{user}", org="o.value")
    + " AND "
    + OWNER_IN_ORG.format(owner="hc.owner_id", org="o.value")
    + ")"
)
THE_RECORD = "COALESCE(%(record)s::uuid, hub.subscription_unnamed(%(owner)s, %(kind)s))"
"""The record a statement concerns: the named one, else the one of `kind` a form without an ID means."""
HOLDS = "SELECT EXISTS (" + _ORG_HOLDS.format(ref="%(ref)s", user="%(owner)s", record=THE_RECORD) + ")"
DUPLICATES = (
    "SELECT p.credential_id, p.owner_id, p.credential_id = hub.subscription_unnamed(p.owner_id, c.kind)"
    " FROM hub.subscription_account p JOIN hub.subscription_own_use s ON s.credential_id = p.credential_id"
    " JOIN hub.credential c ON c.id = p.credential_id AND c.kind = %(kind)s AND c.owner_kind = 'user'"
    " WHERE p.account_ref IS NOT NULL AND (%(owners)s::uuid[] IS NULL OR p.owner_id = ANY(%(owners)s::uuid[]))"
    f" AND EXISTS ({_ORG_HOLDS.format(ref='p.account_ref', user='p.owner_id', record='p.credential_id')})"
    " ORDER BY p.owner_id, p.credential_id"
)
NAME = (
    "INSERT INTO hub.subscription_account (credential_id, owner_id, account_ref, seen_at, source)"
    " SELECT c.id, c.owner_id, %(ref)s, %(at)s, %(source)s FROM hub.credential c"
    " WHERE c.owner_id = %(owner)s AND c.kind = %(kind)s AND c.id = "
    + THE_RECORD
    + f" AND (c.version = 1 OR NOT {SHARED} OR %(at)s >= c.updated_at + {SETTLED})"
    " ON CONFLICT (credential_id) DO UPDATE SET account_ref = EXCLUDED.account_ref, seen_at = EXCLUDED.seen_at,"
    " source = EXCLUDED.source WHERE hub.subscription_account.seen_at <= EXCLUDED.seen_at"
    " AND NOT (hub.subscription_account.source = 'upload'"
    " AND hub.subscription_account.account_ref IS NOT DISTINCT FROM EXCLUDED.account_ref"
    " AND EXISTS (SELECT 1 FROM hub.credential nc WHERE nc.id = EXCLUDED.credential_id"
    " AND hub.subscription_account.seen_at >= nc.updated_at))"
)
"""A measurement that names the account an upload named already leaves that naming as it is while it is of the record's
current version (`same` reads it); one that names another account replaces it, the newer time winning. After a write the
upload did not name - the record moved to an organization, say - its measurements name it as every other one
(`NAMED_NOW`). A reading of a record that can be an organization's subscription (`SHARED`) names nothing within
`SETTLED` of a new version."""


def org_holds(connection: Connection, user: UUID, ref: str, record: UUID | None = None, *, kind: str = FIRST) -> bool:
    """`ref` is an organization's subscription of `kind` for the user (module docstring), other than through `record`
    itself."""
    row = connection.execute(HOLDS, {"ref": ref, "owner": user, "record": record, "kind": kind}).fetchone()
    return bool(row is not None and row[0])


def refuse_duplicate(
    connection: Connection, user: UUID, ref: str | None, record: UUID | None = None, *, kind: str = FIRST
) -> None:
    """`409 subscription_duplicate_account` when the login uploaded for `record` is an organization's subscription for
    the user."""
    if ref is not None and org_holds(connection, user, ref, record, kind=kind):
        raise HubError(DUPLICATE)


def _name(connection: Connection, owner: UUID, record: UUID | None, **naming: object) -> None:
    connection.execute(NAME, {"owner": owner, "record": record, **naming})


UPLOADED = (
    "INSERT INTO hub.subscription_account (credential_id, owner_id, account_ref, seen_at, source)"
    " SELECT c.id, c.owner_id, %(ref)s, %(at)s, 'upload' FROM hub.credential c"
    " WHERE c.owner_id = %(owner)s AND c.kind = %(kind)s AND c.id = "
    + THE_RECORD
    + " ON CONFLICT (credential_id) DO UPDATE SET account_ref = EXCLUDED.account_ref,"
    " seen_at = EXCLUDED.seen_at, source = EXCLUDED.source"
)
"""The upload names the version it writes with the hub's time of that write, also over a reading whose device time
is ahead of the hub's: `same` compares it with the hub's time of the next write only, never with a device's."""


def uploaded(
    connection: Connection,
    owner: UUID,
    ref: str | None,
    now: datetime,
    record: UUID | None = None,
    *,
    kind: str = FIRST,
) -> None:
    """The naming of a record by its upload (module docstring, `UPLOADED`)."""
    connection.execute(UPLOADED, {"owner": owner, "ref": ref, "at": now, "record": record, "kind": kind})


KEPT = (
    "UPDATE hub.subscription_account p SET seen_at = GREATEST(p.seen_at, %(at)s) FROM hub.credential c"
    " WHERE c.id = p.credential_id AND c.owner_id = %(owner)s AND c.kind = %(kind)s AND c.id = "
    + THE_RECORD
    + " AND p.source = 'upload' AND p.seen_at >= c.updated_at"
)
"""The naming of the current version of a record goes on for its next version (`login_kept`)."""


def login_kept(
    connection: Connection, owner: UUID, now: datetime, record: UUID | None = None, *, kind: str = FIRST
) -> None:
    """Before a write that leaves the login alone and names no account (`same_login`): the account the upload of the
    current version named stays the one of the next version, so `same` still knows it."""
    connection.execute(KEPT, {"at": now, "owner": owner, "record": record, "kind": kind})


def login_renewed(connection: Connection, record: UUID, *, version: int, stored_at: datetime, now: datetime) -> None:
    """After a device wrote the record again with the same login (a renewal, a re-seal): the account named for the
    replaced version, `version` of `stored_at`, is the one of the new version as well (`NAMED_NOW`). A naming that was
    of an older version stays one. It takes the naming's row after the write's audit rows, as an outbox push does."""
    connection.execute(
        "UPDATE hub.subscription_account SET seen_at = GREATEST(seen_at, %s)"
        " WHERE credential_id = %s AND (%s OR seen_at >= %s)",
        (now, record, version == 1, stored_at),
    )


def measured(
    connection: Connection, owner: UUID, subscription: UUID | None, ref: str, at: datetime, *, kind: str = FIRST
) -> None:
    """The naming of a record by the device that measured it (module docstring)."""
    _name(connection, owner, subscription, ref=ref, at=at, source="measured", kind=kind)


SAME = (
    "SELECT 1 FROM hub.subscription_account p"
    " JOIN hub.credential c ON c.id = p.credential_id AND c.kind = %(kind)s"
    " WHERE p.credential_id = " + THE_RECORD + " AND p.owner_id = %(owner)s AND p.account_ref = %(ref)s"
    " AND p.source = 'upload' AND p.seen_at >= c.updated_at"
    " FOR UPDATE OF p"
)
"""The upload of the record's current version named the account: both times are the hub's (`UPLOADED`,
kept current by a rotation, `agent_hub.credentials.records`). A measured naming carries a device's time,
which cannot be compared with the hub's write, so it never makes a login the same account. The naming row stays locked
until the upload commits: a measurement of another account waits for it, or commits first and makes this read find
nothing (`NAME` locks the row too), so the upload never keeps the marks on a naming a measurement replaced since. The
row is taken before the write's audit rows, the reverse of an outbox push; the route runs a deadlock victim once
more."""


def same(
    connection: Connection, owner: UUID, ref: str | None, record: UUID | None = None, *, kind: str = FIRST
) -> bool:
    """The upload naming `ref` is a login of the account the record's current version holds (module docstring); read
    before the upload is written."""
    if ref is None:
        return False
    params = {"owner": owner, "ref": ref, "record": record, "kind": kind}
    return connection.execute(SAME, params).fetchone() is not None


def duplicates_read(owners: Iterable[UUID] | None = None, kind: str = FIRST) -> Read:
    """The read of `duplicate_records` and `duplicate_owners`."""
    asked = None if owners is None else [str(owner) for owner in owners]
    return Read(DUPLICATES, {"owners": asked, "kind": kind})


def duplicate_records(connection: Connection, owners: Iterable[UUID] | None = None, kind: str = FIRST) -> set[UUID]:
    """The persons' own subscriptions of `kind` that are duplicates (module docstring)."""
    return {UUID(str(row[0])) for row in kept.rows(connection, duplicates_read(owners, kind))}


def duplicate_owners(connection: Connection, owners: Iterable[UUID] | None = None, kind: str = FIRST) -> list[UUID]:
    """The owners whose record of `kind` a form without an ID means is a duplicate, sorted (module docstring)."""
    return [UUID(str(row[1])) for row in kept.rows(connection, duplicates_read(owners, kind)) if row[2]]
