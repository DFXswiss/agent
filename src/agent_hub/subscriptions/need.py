"""What a subscription needs before it can be measured again (05-runner.md section 10.6a, 03-api.md sections 4.8 and
4.9; 2026-12-01: ""nicht lesbar" darf es nicht geben").

The device that measures a subscription sends its need with the readings (`quota.need`: `cause` and `blocker`,
`agent_hub.usage.outbox`). `store(connection, ...)` keeps it in `hub.subscription_need`, one row per record (a further
subscription by its ID, the primary record of the owner without one). The subscriptions of the second agent program
(`openai_subscription`, ADR-1882), a person's and an organization's alike, are always reported by their ID, by the
device that renews them, in an item of its own beside their readings:

- a report with a need writes the row; `since` - since when the subscription needs something - stays while the row
  exists (but for `unreadable`, below), `cause`, `blocker` and `fetched_at` follow the report. A report older than the
  row changes nothing;
- a report without a need that is not older than the row removes it: the subscription is measurable again (a new
  login, a renewal, a refresh token that worked). A reading that worked removes `login_incomplete` whatever the time of
  either report (`store`, `read`): it proves that the login completed, and a device tells that its need ended only once.
- a reading its provider refused without a need of the device writes the hub's own cause `unreadable` with the blocker
  `manual` (`refused`): such a subscription is never without a need, its owner is told like for every other blocker, and
  `since` is the start of the refusal however often it is read again, by the rule of `agent_hub.subscriptions.order` in
  whatever order the reports arrive: a late reading that worked between two refusals moves it to the newest one
  (`RESTART`). A more specific need stands, a reading that worked ends it (`read`). A device that renews a
  second-program record reports `unavailable` without a need when its renewal worked; that says nothing about the
  reading and leaves this cause alone.
- `login_ending` (ADR-092 section 2) stands behind every other cause: the login works until something else is reported.
  A refused reading replaces it (`refused`). It takes the place of any other cause only after the hub's own proof that
  the login worked since (`_WORKS`), and never on the word of a device that read another version than the stored one;
  the device repeats it, so a report that came too early is made up for. Where it and another cause follow each other,
  the later one has a `since` and a notification of its own.
- a need with a blocker means only a person can go on (a check for humans, a login with the owner's own way, a
  mailbox): when the blocker is new for the row, the owner gets the account-level notification `subscription.attention`
  (`ref` = `<blocker>:<record ID>:<cause>`), unless the same notification is still unread. The row stays until the
  subscription can be measured again; it never expires.
- `login_incomplete` (ADR-1892 section 6e) names the version of the record the device opened. Its whole item changes
  nothing (`counts`) unless what the hub itself knows proves that it is about the stored record; the report's time, the
  device's own, never proves it (its clock may have run ahead then and be right now). So it changes nothing
  - without the ID of its record or about another version than the stored one. New content of a record raises
    its version, and the row goes with its record: a kept report was received after exactly that version was written;
  - about a record whose ID was removed before (`outcomes.REMOVED`), the only way a version comes back: a runner may
    still judge its copy of the record before, and nothing in the report tells the two apart;
  - about a record the hub holds a reading of that worked (`WORKED`), whichever of the two is newer.
  A report not later than the last write of the record or stamped more than `SKEW` in the hub's future is dropped too.
- a record from before without an address that needs a person leaves every list, whatever its need was before. Its owner
  is told so once (`unlisted`, the job `subscriptions.addresses`), also when an older notification named the same
  blocker.

`of_owner(connection, owner)` gives every row of an owner for `GET /v1/me/subscriptions` (`need` of each row), and
`of_records(connection, records)` those of the records named, also of other owners (`shared` of the same answer);
`agent_hub.subscriptions.store.family_records` reads the row of an own login of the second program with its record.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.auth.gate import TIME_WINDOW_SECONDS
from agent_hub.crypto.encoding import format_time
from agent_hub.notifications import rules
from agent_hub.notifications.rules import Notification
from agent_hub.subscriptions import order
from agent_hub.subscriptions.outcomes import ADDRESS_UNKNOWN, INCOMPLETE, REMOVED, UNSHOWN
from agent_hub.subscriptions.reported import KEPT_BY_OWNER, kind_of

Connection = psycopg.Connection[Any]
KIND = "subscription.attention"
PRIMARY = "SELECT id FROM hub.credential WHERE owner_id = %s AND kind = 'claude_subscription' AND is_primary"
UNREADABLE, MANUAL, LOGIN_ENDING = "unreadable", "manual", "login_ending"
_SINCE = (
    f" since = CASE WHEN (hub.subscription_need.cause = '{LOGIN_ENDING}') <> (EXCLUDED.cause = '{LOGIN_ENDING}')"
    " THEN EXCLUDED.since ELSE hub.subscription_need.since END,"
)
"""The login works while `login_ending` stands, so the cause after it starts anew, and so does `login_ending` after
another one."""
BEFORE = (
    f"SELECT CASE WHEN (cause = '{LOGIN_ENDING}') <> (%s::text = '{LOGIN_ENDING}') THEN NULL ELSE blocker END"
    " FROM hub.subscription_need WHERE credential_id = %s FOR UPDATE"
)
"""The blocker the owner was told of already, given the cause that comes now: none where `login_ending` and another
cause follow each other."""
LOGIN_AT = "CASE WHEN c.login_kept_version = c.version THEN c.login_at ELSE c.updated_at END"
"""The text of `agent_hub.credentials.records.LOGIN_AT`, as in `agent_hub.models.limits`: this module imports nothing of
the credentials area. `tests/platform/hub/usage/test_subscription_need.py` compares the two."""
_WORKS = (
    f"(EXCLUDED.cause <> '{LOGIN_ENDING}' OR hub.subscription_need.cause = '{LOGIN_ENDING}' OR %(readable)s"
    " OR EXISTS (SELECT 1 FROM hub.subscription_quota q JOIN hub.credential c ON c.id = q.credential_id"
    " WHERE q.credential_id = hub.subscription_need.credential_id AND NOT q.unreadable"
    " AND q.fetched_at > hub.subscription_need.fetched_at AND q.fetched_at > c.updated_at)"
    " OR EXISTS (SELECT 1 FROM hub.credential c WHERE c.id = hub.subscription_need.credential_id"
    f" AND c.sig = %(sig)s::bytea AND {LOGIN_AT} > hub.subscription_need.fetched_at))"
)
"""`login_ending` takes the place of another cause, whichever it is, only when the hub knows that the login worked after
it: the report is itself a reading that worked, the hub holds one from after the cause and after the last write of the
record (an older one may be of the version before), or the cause is from before the stored login was written
(`LOGIN_AT`) and the device read the stored version. A write that keeps the login, such as a new key or an address,
proves nothing: the refused login is in it. The device's word alone never counts: it may rest on a reading from before
another device's refusal."""
UPSERT = (
    "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id,"
    " record_version)"
    " SELECT c.id, c.owner_id, %(cause)s::text, %(blocker)s, %(fetched)s, %(fetched)s, %(device)s,"
    " %(version)s::integer FROM hub.credential c"
    " WHERE c.id = %(id)s AND c.owner_id = %(owner)s AND c.kind IN ('claude_subscription', 'openai_subscription')"
    " AND (%(version)s::integer IS NULL OR c.version = %(version)s)"
    f" AND (%(cause)s::text <> '{LOGIN_ENDING}' OR %(sig)s::bytea IS NULL OR c.sig = %(sig)s::bytea)"
    f" ON CONFLICT (credential_id) DO UPDATE SET{_SINCE} cause = EXCLUDED.cause, blocker = EXCLUDED.blocker,"
    " fetched_at = EXCLUDED.fetched_at, device_id = EXCLUDED.device_id,"
    " record_version = EXCLUDED.record_version"
    f" WHERE hub.subscription_need.fetched_at <= EXCLUDED.fetched_at AND {_WORKS}"
    " RETURNING credential_id"
)
"""The end of a login is one of the version the device read, so `login_ending` of another version changes nothing."""
CLEAR = "DELETE FROM hub.subscription_need WHERE credential_id = %s AND owner_id = %s AND fetched_at <= %s"
CLEAR_WORKED = (
    "DELETE FROM hub.subscription_need WHERE credential_id = %s AND owner_id = %s"
    f" AND (fetched_at <= %s OR cause = '{INCOMPLETE}')"
)
"""After a reading that worked (module docstring)."""
CLEAR_INCOMPLETE = (
    f"DELETE FROM hub.subscription_need WHERE credential_id = %s AND owner_id = %s AND cause = '{INCOMPLETE}'"
)
"""After one that came with another need, which takes the place of the ended one."""
CLEAR_REPORTED = f"{CLEAR} AND cause <> '{UNREADABLE}'"
"""Ends the need a device reported, never the hub's own one: the report has no reading that worked."""
CLEAR_READ = f"{CLEAR_WORKED} AND cause IN ('{UNREADABLE}', '{INCOMPLETE}')"
"""After a reading of the second program that worked: its device reports every other need, and its end, apart."""
RESTART = (
    "UPDATE hub.subscription_need SET since = fetched_at WHERE credential_id = %(id)s AND owner_id = %(owner)s"
    f" AND cause = '{UNREADABLE}' AND " + order.interrupts(order.AT, start="since", newest="fetched_at")
)
"""After a reading that worked but came late: the refusal starts again with the newest one, as the kept reading's does
(`agent_hub.subscriptions.order`)."""
REFUSED = (
    "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id)"
    f" SELECT c.id, c.owner_id, '{UNREADABLE}', '{MANUAL}', %(fetched)s, %(fetched)s, %(device)s"
    " FROM hub.credential c WHERE c.id = %(id)s AND c.owner_id = %(owner)s AND c.kind = %(kind)s"
    " AND NOT EXISTS (SELECT 1 FROM hub.subscription_quota q"
    " WHERE q.credential_id = c.id AND NOT q.unreadable AND q.fetched_at >= %(fetched)s)"
    f" AND NOT ({KEPT_BY_OWNER} AND EXISTS (SELECT 1 FROM hub.quota_snapshot s"
    " WHERE s.owner_id = c.owner_id AND s.fetched_at >= %(fetched)s))"
    f" ON CONFLICT (credential_id) DO UPDATE SET{_SINCE} cause = EXCLUDED.cause, blocker = EXCLUDED.blocker,"
    " fetched_at = EXCLUDED.fetched_at, device_id = EXCLUDED.device_id, record_version = NULL"
    " WHERE hub.subscription_need.fetched_at <= EXCLUDED.fetched_at"
    f" AND (hub.subscription_need.cause IN ('{UNREADABLE}', '{LOGIN_ENDING}') OR %(replace)s)"
    " RETURNING credential_id"
)
"""The hub's own need of a refused reading (module docstring); none for a refusal that is not newer than a
reading that worked (`agent_hub.subscriptions.order`)."""


SKEW = timedelta(seconds=TIME_WINDOW_SECONDS)
"""The most a device's clock is off while it sends a request (`agent_hub.auth.gate`). It bounds no time a report names:
the report may have waited while the clock was set right."""
WORKED = (
    "(EXISTS (SELECT 1 FROM hub.subscription_quota q WHERE q.credential_id = c.id AND NOT q.unreadable)"
    f" OR ({KEPT_BY_OWNER} AND EXISTS (SELECT 1 FROM hub.quota_snapshot s WHERE s.owner_id = c.owner_id)))"
)
"""Over a record `c`: the hub holds a reading of it that worked. It goes with its record (`outcomes.forget` for one kept
by the owner)."""
STALE = (
    "DELETE FROM hub.subscription_need n USING hub.credential c WHERE c.id = n.credential_id"
    f" AND n.cause = '{INCOMPLETE}' AND ({REMOVED} OR {WORKED}) RETURNING n.credential_id"
)
"""Ends the reports an earlier hub kept of records they do not count for (`standing`), which would stay in no list: the
device does not tell again that such a need ended. By the partial index `subscription_need_incomplete`; the records."""


def standing(at: str) -> str:
    """Over a record `c`: a `login_incomplete` report of the time `at`, an SQL expression, is not from the hub's future
    (the parameter `latest`), no record of its ID was removed and no reading of the record worked."""
    return f"{at} <= %(latest)s AND NOT {REMOVED} AND NOT {WORKED}"


COUNTS = (
    "SELECT 1 FROM hub.credential c WHERE c.id = %(id)s AND c.owner_id = %(owner)s AND c.version = %(version)s"
    f" AND c.updated_at < %(fetched)s AND {standing('%(fetched)s')} FOR KEY SHARE OF c"
)
"""The lock keeps the record from being removed and stored again before the report is kept."""


def counts(
    connection: Connection,
    *,
    owner: UUID,
    subscription: UUID | None,
    version: int | None,
    fetched_at: datetime,
    now: datetime,
) -> bool:
    """Whether a `login_incomplete` report is about the stored record (module docstring)."""
    if subscription is None:
        return False
    names = {"id": subscription, "owner": owner, "version": version, "fetched": fetched_at, "latest": now + SKEW}
    return connection.execute(COUNTS, names).fetchone() is not None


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
    readable: bool = True,
    sig: bytes | None = None,
) -> list[Notification]:
    """Keep or clear the need of one record (module docstring); the notification rows written (sent after the
    commit). `readable`: the report carries a reading that worked; `sig`: the signature of the version the device read,
    None when the report names none."""
    record = record_of(connection, owner, subscription)
    if record is None:
        return []
    if readable:
        connection.execute(RESTART, {"id": record, "owner": owner, "at": fetched_at})
    if need is None:
        connection.execute(CLEAR_WORKED if readable else CLEAR_REPORTED, (record, owner, fetched_at))
        return []
    cause, blocker, version = need
    if readable and cause != INCOMPLETE:
        connection.execute(CLEAR_INCOMPLETE, (record, owner))
    before = connection.execute(BEFORE, (cause, record)).fetchone()
    values = {"id": record, "owner": owner, "cause": cause, "blocker": blocker, "fetched": fetched_at}
    values |= {"device": device, "version": version, "readable": readable, "sig": sig}
    if connection.execute(UPSERT, values).fetchone() is None:
        # an older report, one about another version, an end without a proof that the login works (`_WORKS`), or one
        # about a record that is not the owner's subscription
        return []
    # an unfinished login is removed (`agent_hub.subscriptions.unfinished`), so nobody has to act on it
    if blocker is None or cause == INCOMPLETE or (before is not None and before[0] == blocker):
        return []
    return _tell(connection, owner, f"{blocker}:{record}:{cause}", now)


def refused(
    connection: Connection,
    *,
    owner: UUID,
    subscription: UUID | None,
    fetched_at: datetime,
    device: UUID,
    now: datetime,
    family: str | None = None,
) -> list[Notification]:
    """Keep the hub's need of a reading the provider refused, which its device reported without one (module docstring);
    the notification rows written. `family`: what the item of the reading names (`reported.kind_of`). With one, the
    device that renews the record reports its needs apart, so a stored one stands; without one the report says that the
    need before it has ended."""
    record = record_of(connection, owner, subscription) if family is None else subscription
    if record is None:
        return []
    before = connection.execute(BEFORE, (UNREADABLE, record)).fetchone()
    values = {"id": record, "owner": owner, "kind": kind_of(family), "fetched": fetched_at, "device": device}
    if connection.execute(REFUSED, {**values, "replace": family is None}).fetchone() is None:
        return []
    if before is not None and before[0] == MANUAL:
        return []
    return _tell(connection, owner, f"{MANUAL}:{record}:{UNREADABLE}", now)


UNLISTED = (
    "SELECT c.id, c.owner_id FROM hub.credential c JOIN hub.subscription_need n ON n.credential_id = c.id"
    " WHERE c.id = ANY(%s::uuid[]) AND c.address_legacy AND n.blocker IS NOT NULL"
    f" AND n.cause <> '{INCOMPLETE}' ORDER BY c.id"
)
"""Those of the given records from before that are in no list until their owner acts."""
TOLD = "SELECT 1 FROM hub.notification WHERE recipient_id = %s AND kind = %s AND ref = %s"


def unlisted(connection: Connection, now: datetime, records: Sequence[UUID]) -> list[Notification]:
    """Tell everybody who can act on one of `records` in `UNLISTED`, once per person and record (module docstring)."""
    written = []
    for record, owner in connection.execute(UNLISTED, (list(records),)).fetchall():
        ref = f"{MANUAL}:{record}:{ADDRESS_UNKNOWN}"
        for person in recipients(connection, UUID(str(owner))):
            if connection.execute(TOLD, (person, KIND, ref)).fetchone() is None:
                written += rules.write_account(connection, person, KIND, now, ref=ref)
    return written


def read(connection: Connection, *, owner: UUID, record: UUID, fetched_at: datetime) -> None:
    """A reading of a second-program record that worked ends the hub's own need of it and `login_incomplete`; a late one
    between two refusals moves the start of the hub's own need (`RESTART`)."""
    connection.execute(RESTART, {"id": record, "owner": owner, "at": fetched_at})
    connection.execute(CLEAR_READ, (record, owner, fetched_at))


def _tell(connection: Connection, owner: UUID, ref: str, now: datetime) -> list[Notification]:
    """The notifications of a new blocker to everybody who can act on it."""
    return [row for person in recipients(connection, owner) for row in notify(connection, person, ref, now)]


def recipients(connection: Connection, owner: UUID) -> list[UUID]:
    """The owner; for an organization's subscription (ADR-1892) every active admin of it, alike."""
    return [UUID(str(row[0])) for row in connection.execute(_ORG_ADMINS, (owner,))] or [owner]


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


def body(cause: str, blocker: str | None, since: datetime) -> dict[str, Any]:
    """`subscription_need` of a stored row."""
    return {"cause": cause, "blocker": blocker, "since": format_time(since)}


def of_owner(connection: Connection, owner: UUID) -> dict[UUID, dict[str, Any]]:
    """Record ID -> `subscription_need` of every row of the owner but those of a record in no list (`UNSHOWN`): after
    its new login such a row stays until the next reading and says nothing of that login."""
    rows = connection.execute(
        "SELECT credential_id, cause, blocker, since FROM hub.subscription_need"
        " WHERE owner_id = %s AND cause <> ALL(%s::text[])",
        (owner, list(UNSHOWN)),
    ).fetchall()
    return {UUID(str(row[0])): body(row[1], row[2], row[3]) for row in rows}


def of_records(connection: Connection, records: Sequence[UUID]) -> dict[UUID, dict[str, Any]]:
    """`of_owner` for the records named, whoever owns them; one statement for all, none without a record."""
    if not records:
        return {}
    rows = connection.execute(
        "SELECT credential_id, cause, blocker, since FROM hub.subscription_need"
        " WHERE credential_id = ANY(%s::uuid[]) AND cause <> ALL(%s::text[])",
        (list(records), list(UNSHOWN)),
    ).fetchall()
    return {UUID(str(row[0])): body(row[1], row[2], row[3]) for row in rows}
