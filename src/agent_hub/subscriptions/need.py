"""What a subscription needs before it can be measured again (05-runner.md section 10.6a, 03-api.md sections 4.8 and
4.9; 2026-12-01: ""nicht lesbar" darf es nicht geben").

The device that measures a subscription sends its need with the readings (`quota.need`: `cause` and `blocker`,
`agent_hub.usage.outbox`). `store(connection, ...)` keeps it in `hub.subscription_need`, one row per record (a further
subscription by its ID, the primary record of the owner without one). An organization's subscriptions of the second
agent program (`openai_subscription`, ADR-1882) are reported by their ID alike, by the device that renews them, which
reads no quota of them:

- a report with a need writes the row; `since` - since when the subscription needs something - stays while the row
  exists, `cause`, `blocker` and `fetched_at` follow the report. A report older than the row changes nothing;
- a report without a need that is not older than the row removes it: the subscription is measurable again (a new
  login, a renewal, a refresh token that worked).
- a need with a blocker means only a person can go on (a check for humans, a login with the owner's own way, a
  mailbox): when the blocker is new for the row, the owner gets the account-level notification `subscription.attention`
  (`ref` = `<blocker>:<record ID>:<cause>`), unless the same notification is still unread. The row stays until the
  subscription can be measured again; it never expires.
- `login_incomplete` (ADR-1892 section 6e) names the version of the record the device opened; about another version than
  the stored one it changes nothing.

`of_owner(connection, owner)` gives every row of an owner for `GET /v1/me/subscriptions` (`need` of each row).
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.crypto.encoding import format_time
from agent_hub.notifications import rules
from agent_hub.notifications.rules import Notification
from agent_hub.subscriptions.outcomes import INCOMPLETE, UNSHOWN

Connection = psycopg.Connection[Any]
KIND = "subscription.attention"
PRIMARY = "SELECT id FROM hub.credential WHERE owner_id = %s AND kind = 'claude_subscription' AND is_primary"
UPSERT = (
    "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id,"
    " record_version)"
    " SELECT c.id, c.owner_id, %(cause)s, %(blocker)s, %(fetched)s, %(fetched)s, %(device)s,"
    " %(version)s::integer FROM hub.credential c"
    " WHERE c.id = %(id)s AND c.owner_id = %(owner)s AND c.kind IN ('claude_subscription', 'openai_subscription')"
    " AND (%(version)s::integer IS NULL OR c.version = %(version)s)"
    " ON CONFLICT (credential_id) DO UPDATE SET cause = EXCLUDED.cause, blocker = EXCLUDED.blocker,"
    " fetched_at = EXCLUDED.fetched_at, device_id = EXCLUDED.device_id,"
    " record_version = EXCLUDED.record_version"
    " WHERE hub.subscription_need.fetched_at <= EXCLUDED.fetched_at"
    " RETURNING credential_id"
)
CLEAR = "DELETE FROM hub.subscription_need WHERE credential_id = %s AND owner_id = %s AND fetched_at <= %s"


def record_of(connection: Connection, owner: UUID, subscription: UUID | None) -> UUID | None:
    """The record a report is about: the further subscription, else the owner's primary record (None without one)."""
    if subscription is not None:
        return subscription
    found = connection.execute(PRIMARY, (owner,)).fetchone()
    return None if found is None else UUID(str(found[0]))


def store(
    connection: Connection,
    *,
    owner: UUID,
    subscription: UUID | None,
    need: tuple[str, str | None, int | None] | None,
    fetched_at: datetime,
    device: UUID,
    now: datetime,
) -> list[Notification]:
    """Keep or clear the need of one record (module docstring); the notification rows written (sent after the
    commit)."""
    record = record_of(connection, owner, subscription)
    if record is None:
        return []
    if need is None:
        connection.execute(CLEAR, (record, owner, fetched_at))
        return []
    cause, blocker, version = need
    before = connection.execute(
        "SELECT blocker FROM hub.subscription_need WHERE credential_id = %s FOR UPDATE", (record,)
    ).fetchone()
    values = {"id": record, "owner": owner, "cause": cause, "blocker": blocker, "fetched": fetched_at}
    if connection.execute(UPSERT, {**values, "device": device, "version": version}).fetchone() is None:
        return []  # an older report, one about another version, or a record that is not the owner's subscription
    # an unfinished login is removed (`agent_hub.subscriptions.unfinished`), so nobody has to act on it
    if blocker is None or cause == INCOMPLETE or (before is not None and before[0] == blocker):
        return []
    ref = f"{blocker}:{record}:{cause}"
    # an organization's subscription (ADR-1892): every active admin of it is told, alike
    admins = [UUID(str(row[0])) for row in connection.execute(_ORG_ADMINS, (owner,))]
    return [row for person in admins or [owner] for row in notify(connection, person, ref, now)]


_ORG_ADMINS = (
    "SELECT principal_id FROM hub.org_member WHERE org_id = %s AND role = 'admin' AND removed_seq IS NULL"
    " ORDER BY principal_id"
)
"""The active admins of an organization that owns a subscription; none for a user's subscription."""


def notify(connection: Connection, owner: UUID, ref: str, now: datetime) -> list[Notification]:
    """`subscription.attention` to the owner, unless the same one is still unread."""
    unread = connection.execute(
        "SELECT 1 FROM hub.notification WHERE recipient_id = %s AND kind = %s AND ref = %s AND read_at IS NULL",
        (owner, KIND, ref),
    ).fetchone()
    if unread is not None:
        return []
    return rules.write_account(connection, owner, KIND, now, ref=ref)


def of_owner(connection: Connection, owner: UUID) -> dict[UUID, dict[str, Any]]:
    """Record ID -> `subscription_need` of every row of the owner but those of a record in no list (`UNSHOWN`): after
    its new login such a row stays until the next reading and says nothing of that login."""
    rows = connection.execute(
        "SELECT credential_id, cause, blocker, since FROM hub.subscription_need"
        " WHERE owner_id = %s AND cause <> ALL(%s::text[])",
        (owner, list(UNSHOWN)),
    ).fetchall()
    return {UUID(str(row[0])): {"cause": row[1], "blocker": row[2], "since": format_time(row[3])} for row in rows}
