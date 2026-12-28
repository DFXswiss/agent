"""The Claude account behind a subscription record and the duplicates it reveals (HOT-39, ADR-081 section 8).

The hub never sees a token; the agent tool that uploads a login and the device that measures a subscription name its
account as `account_ref` (`agent_runner.quota.account`). `hub.subscription_account` keeps the newest naming per record
(`account_ref` None when a write named none; for a measurement the newer `seen_at` wins, so a late reading of a
replaced token does not name the old account again).
A measurement that names the account an upload named already leaves that naming as it is (`same`).
An upload replaces the stored naming also when its `seen_at` is ahead of the hub's time (`UPLOADED`).

An account is **an organization's subscription for a user** when a subscription record (of any owner) names
it and the plaintext mirror of its use (`hub.subscription_use`) lists an organization the user and the record's owner
are both active members of - the membership condition of the one rule of list and placement
(`agent_hub.subscriptions.shared.OWNER_IN_ORG`, ADR-788): a record the rule does not release for the user's
organizations never serves the user's sessions, so it never makes the user's own subscription a duplicate.
An own subscription (a record that serves the user's own sessions, `hub.subscription_own_use`) of the account of
**another** such record is a **duplicate**: it would come first in the selection (ADR-081 section 3) and spend the same
quota twice. A record that has both uses is no duplicate of itself.

- `refuse_duplicate(connection, user, ref)`: `409 subscription_duplicate_account` when `ref` is an organization's
  subscription for the user (the upload of `PUT /v1/me/credentials/claude_subscription`).
- `uploaded(connection, owner, ref, now)`: the naming of the uploaded record after such an upload (None: the client
  named no account).
- `measured(connection, owner, subscription, ref, at)`: the naming of a measuring device (`quota.account_ref`) of the
  owner's record `subscription`; a record that is gone is left alone.
- `duplicate_records(connection, owners)`: the own subscriptions of `owners` (of all owners when None) that are
  duplicates; `duplicate_owners`: the owners whose record a form without an ID means is one.
- `same(connection, owner, ref)`: an upload is a login of the account its current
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
from agent_hub.subscriptions.shared import OWNER_IN_ORG

Connection = psycopg.Connection[Any]
DUPLICATE = "subscription_duplicate_account"

# a subscription naming the account that the one rule releases for an organization of the user (module
# docstring): its mirrored use lists an organization the user and its owner are both active members of
_ORG_HOLDS = (
    "SELECT 1 FROM hub.subscription_account h"
    " JOIN hub.credential hc ON hc.id = h.credential_id AND hc.kind = 'claude_subscription'"
    " JOIN hub.subscription_use u ON u.credential_id = h.credential_id"
    " WHERE h.account_ref = {ref} AND h.credential_id IS DISTINCT FROM {record}"
    " AND EXISTS (SELECT 1 FROM jsonb_array_elements_text(u.orgs) o(value) WHERE "
    + OWNER_IN_ORG.format(owner="{user}", org="o.value")
    + " AND "
    + OWNER_IN_ORG.format(owner="hc.owner_id", org="o.value")
    + ")"
)
UNNAMED = "hub.subscription_unnamed({owner}, {kind})"
THE_RECORD = "COALESCE(%(record)s::uuid, " + UNNAMED.format(owner="%(owner)s", kind="{kind}") + ")"
"""The record a statement concerns: the named one, else the one a form without an ID means, of the kind the statement
reads (`kind`, its column)."""
HOLDS = (
    "SELECT EXISTS ("
    + _ORG_HOLDS.format(ref="%(ref)s", user="%(owner)s", record=THE_RECORD.format(kind="hc.kind"))
    + ")"
)
DUPLICATES = (
    f"SELECT p.credential_id, p.owner_id, p.credential_id = {UNNAMED.format(owner='p.owner_id', kind='o.kind')}"
    " FROM hub.subscription_account p JOIN hub.subscription_own_use o ON o.credential_id = p.credential_id"
    " AND o.kind = 'claude_subscription'"
    " WHERE p.account_ref IS NOT NULL AND (%(owners)s::uuid[] IS NULL OR p.owner_id = ANY(%(owners)s::uuid[]))"
    f" AND EXISTS ({_ORG_HOLDS.format(ref='p.account_ref', user='p.owner_id', record='p.credential_id')})"
    " ORDER BY p.owner_id, p.credential_id"
)
NAME = (
    "INSERT INTO hub.subscription_account (credential_id, owner_id, account_ref, seen_at, source)"
    " SELECT c.id, c.owner_id, %(ref)s, %(at)s, %(source)s FROM hub.credential c"
    " WHERE c.owner_id = %(owner)s AND c.kind = 'claude_subscription' AND c.id = "
    + THE_RECORD.format(kind="c.kind")
    + " ON CONFLICT (credential_id) DO UPDATE SET account_ref = EXCLUDED.account_ref, seen_at = EXCLUDED.seen_at,"
    " source = EXCLUDED.source WHERE hub.subscription_account.seen_at <= EXCLUDED.seen_at"
    " AND NOT (hub.subscription_account.source = 'upload'"
    " AND hub.subscription_account.account_ref IS NOT DISTINCT FROM EXCLUDED.account_ref)"
)
"""A measurement that names the account an upload named already leaves that naming as it is (`same` reads it); one
that names another account replaces it, the newer time winning."""


def org_holds(connection: Connection, user: UUID, ref: str, record: UUID | None = None) -> bool:
    """`ref` is an organization's subscription for the user (module docstring), other than through `record` itself."""
    row = connection.execute(HOLDS, {"ref": ref, "owner": user, "record": record}).fetchone()
    return bool(row is not None and row[0])


def refuse_duplicate(connection: Connection, user: UUID, ref: str | None, record: UUID | None = None) -> None:
    """`409 subscription_duplicate_account` when the login uploaded for `record` is an organization's subscription for
    the user."""
    if ref is not None and org_holds(connection, user, ref, record):
        raise HubError(DUPLICATE)


def _name(connection: Connection, owner: UUID, record: UUID | None, **naming: object) -> None:
    connection.execute(NAME, {"owner": owner, "record": record, **naming})


UPLOADED = (
    "INSERT INTO hub.subscription_account (credential_id, owner_id, account_ref, seen_at, source)"
    " SELECT c.id, c.owner_id, %(ref)s, %(at)s, 'upload' FROM hub.credential c"
    " WHERE c.owner_id = %(owner)s AND c.kind = 'claude_subscription' AND c.id = "
    + THE_RECORD.format(kind="c.kind")
    + " ON CONFLICT (credential_id) DO UPDATE SET account_ref = EXCLUDED.account_ref,"
    " seen_at = EXCLUDED.seen_at, source = EXCLUDED.source"
)
"""The upload names the version it writes with the hub's time of that write, also over a reading whose device time
is ahead of the hub's: `same` compares it with the hub's time of the next write only, never with a device's."""


def uploaded(connection: Connection, owner: UUID, ref: str | None, now: datetime, record: UUID | None = None) -> None:
    """The naming of a record by its upload (module docstring, `UPLOADED`)."""
    connection.execute(UPLOADED, {"owner": owner, "ref": ref, "at": now, "record": record})


def measured(connection: Connection, owner: UUID, subscription: UUID | None, ref: str, at: datetime) -> None:
    """The naming of a record by the device that measured it (module docstring)."""
    _name(connection, owner, subscription, ref=ref, at=at, source="measured")


SAME = (
    "SELECT 1 FROM hub.subscription_account p"
    " JOIN hub.credential c ON c.id = p.credential_id AND c.kind = 'claude_subscription'"
    " WHERE p.credential_id = "
    + THE_RECORD.format(kind="c.kind")
    + " AND p.owner_id = %(owner)s AND p.account_ref = %(ref)s"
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


def same(connection: Connection, owner: UUID, ref: str | None, record: UUID | None = None) -> bool:
    """The upload naming `ref` is a login of the account the record's current version holds (module docstring); read
    before the upload is written."""
    if ref is None:
        return False
    return connection.execute(SAME, {"owner": owner, "ref": ref, "record": record}).fetchone() is not None


def duplicates_read(owners: Iterable[UUID] | None = None) -> Read:
    """The read of `duplicate_records` and `duplicate_owners`."""
    return Read(DUPLICATES, {"owners": None if owners is None else [str(owner) for owner in owners]})


def duplicate_records(connection: Connection, owners: Iterable[UUID] | None = None) -> set[UUID]:
    """The own subscriptions that are duplicates (module docstring)."""
    return {UUID(str(row[0])) for row in kept.rows(connection, duplicates_read(owners))}


def duplicate_owners(connection: Connection, owners: Iterable[UUID] | None = None) -> list[UUID]:
    """The owners whose record a form without an ID means is a duplicate, sorted (module docstring)."""
    return [UUID(str(row[1])) for row in kept.rows(connection, duplicates_read(owners)) if row[2]]
