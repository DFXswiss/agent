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
- once the platform makes no own login of the record any more, the report says since when (`given_up_at`), which tells
  it from one that is still tried again with the same blocker; the next report without the time takes it away;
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
- a need with a blocker means only a person can go on (a check for humans, a login with the owner's own way, a
  mailbox): when the blocker is new for the row, the owner gets the account-level notification `subscription.attention`
  (`ref` = `<blocker>:<record ID>:<cause>`), unless the same notification is still unread. The row stays until the
  subscription can be measured again; it never expires.
- a new cause with the same blocker is told as well, whichever it is, so an early word that a login ends does not
  silence its end: once per cause while the need lasts (`TOLD_SINCE`). It takes the place of an unread notification
  about the cause before it, which is marked read, so a person always sees the newest one. The hub's own `unreadable`
  says less than a need with the blocker `manual` before it, so it is not told after one (`refused`).
- the admins of an organization are not told one by one of subscriptions that need a person at the same time: with the
  second one, an admin's unread notifications of the organization's subscriptions are marked read and one takes their
  place (`several:<organization ID>:logins`), and while it is unread no further one is written (`_tell_one`). It opens
  the list of the organizations' subscriptions that wait for a person, which names each with its reason and since when;
  the hub cannot name them itself, because it reads no name of a subscription. No lock is needed: one device at a time
  measures an organization and pushes its reports one after the other. A subscription that list does not name is always
  told alone, with its own link, and never counted with the others (`_alone`): a record from before without an address
  (`address_unknown`, or any other need of it). So is `provider_refused`: its writer looks for its own notifications.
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
from agent_hub.notifications.view import LOGINS, SEVERAL
from agent_hub.subscriptions import order
from agent_hub.subscriptions.outcomes import ADDRESS_UNKNOWN, INCOMPLETE, REMOVED, UNFINISHED, UNSHOWN
from agent_hub.subscriptions.reported import KEPT_BY_OWNER, kind_of

Connection = psycopg.Connection[Any]
KIND = "subscription.attention"
PRIMARY = "SELECT id FROM hub.credential WHERE owner_id = %s AND kind = 'claude_subscription' AND is_primary"
UPSERT = (
    "INSERT INTO hub.subscription_need (credential_id, owner_id, cause, blocker, since, fetched_at, device_id,"
    " record_version, given_up_at)"
    " SELECT c.id, c.owner_id, %(cause)s, %(blocker)s, %(fetched)s, %(fetched)s, %(device)s,"
    " %(version)s::integer, %(given_up)s::timestamptz FROM hub.credential c"
    " WHERE c.id = %(id)s AND c.owner_id = %(owner)s AND c.kind IN ('claude_subscription', 'openai_subscription')"
    " AND (%(version)s::integer IS NULL OR c.version = %(version)s)"
    " ON CONFLICT (credential_id) DO UPDATE SET cause = EXCLUDED.cause, blocker = EXCLUDED.blocker,"
    " fetched_at = EXCLUDED.fetched_at, device_id = EXCLUDED.device_id,"
    " record_version = EXCLUDED.record_version, given_up_at = EXCLUDED.given_up_at"
    " WHERE hub.subscription_need.fetched_at <= EXCLUDED.fetched_at"
    " RETURNING credential_id"
)
UNREADABLE, MANUAL = "unreadable", "manual"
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
    " ON CONFLICT (credential_id) DO UPDATE SET cause = EXCLUDED.cause, blocker = EXCLUDED.blocker,"
    " fetched_at = EXCLUDED.fetched_at, device_id = EXCLUDED.device_id, record_version = NULL, given_up_at = NULL"
    " WHERE hub.subscription_need.fetched_at <= EXCLUDED.fetched_at"
    f" AND (hub.subscription_need.cause = '{UNREADABLE}' OR %(replace)s)"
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
    given_up_at: datetime | None = None,
) -> list[Notification]:
    """Keep or clear the need of one record (module docstring); the notification rows written (sent after the
    commit). `readable`: the report carries a reading that worked; `given_up_at`: since when the platform no longer
    logs the record in by itself."""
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
    before = connection.execute(
        "SELECT blocker, cause, since FROM hub.subscription_need WHERE credential_id = %s FOR UPDATE", (record,)
    ).fetchone()
    values = {"id": record, "owner": owner, "cause": cause, "blocker": blocker, "fetched": fetched_at}
    values |= {"device": device, "version": version, "given_up": given_up_at}
    if connection.execute(UPSERT, values).fetchone() is None:
        return []  # an older report, one about another version, or a record that is not the owner's subscription
    # an unfinished login is removed (`agent_hub.subscriptions.unfinished`), so nobody has to act on it
    if blocker is None or cause == INCOMPLETE or (before is not None and before[:2] == (blocker, cause)):
        return []
    since = before[2] if before is not None and before[0] == blocker else None
    return _tell(connection, owner, record, f"{blocker}:{record}:{cause}", now, since=since)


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
    before = connection.execute(
        "SELECT blocker FROM hub.subscription_need WHERE credential_id = %s FOR UPDATE", (record,)
    ).fetchone()
    values = {"id": record, "owner": owner, "kind": kind_of(family), "fetched": fetched_at, "device": device}
    if connection.execute(REFUSED, {**values, "replace": family is None}).fetchone() is None:
        return []
    if before is not None and before[0] == MANUAL:
        return []
    return _tell(connection, owner, record, f"{MANUAL}:{record}:{UNREADABLE}", now)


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


TOLD_SINCE = f"{TOLD} AND created_at >= %s LIMIT 1"
"""A person was told of this cause since the need began."""
APART = (ADDRESS_UNKNOWN, "provider_refused")
"""The causes whose notifications stay one per subscription (module docstring)."""
_UNREAD_OF = (
    f"FROM hub.notification n WHERE n.recipient_id = %s AND n.kind = '{KIND}' AND n.read_at IS NULL"
    " AND split_part(n.ref, ':', 3) <> ALL(%s::text[])"
)
"""The unread notifications of a person about subscriptions but those of `APART`, by the partial index
`notification_subscription_unread`, which needs the kind as a literal."""
_ABOUT = f"SELECT n.id {_UNREAD_OF} AND split_part(n.ref, ':', 2) = %s AND n.ref <> %s"
"""Those about one subscription that say something else than the given one."""
_UNLISTED = f"SELECT 1 FROM hub.credential c WHERE c.id = %s AND {UNFINISHED}"
_OPEN = (
    f"WITH unread AS MATERIALIZED (SELECT n.id, split_part(n.ref, ':', 2) AS record {_UNREAD_OF})"
    " SELECT u.id, c.id FROM unread u JOIN hub.credential c ON c.id::text = u.record AND c.owner_id = %s"
    f" JOIN hub.subscription_need w ON w.credential_id = c.id AND w.blocker IS NOT NULL WHERE NOT {UNFINISHED}"
)
"""The unread notifications of a person about the subscriptions of an organization that wait for a person and that the
list of several names (`UNFINISHED`)."""
_REPLACED = f"UPDATE hub.notification SET read_at = %s WHERE id = ANY(%s::uuid[]) RETURNING {rules.COLUMNS}"


def _tell(
    connection: Connection, owner: UUID, record: UUID, ref: str, now: datetime, *, since: datetime | None = None
) -> list[Notification]:
    """The notifications of a new blocker to everybody who can act on it; `since`: only the cause is new, of a need
    that began then (module docstring)."""
    admins = _admins(connection, owner)
    people = admins or [owner]
    if since is not None:
        people = [who for who in people if connection.execute(TOLD_SINCE, (who, KIND, ref, since)).fetchone() is None]
    org = owner if admins and not _alone(connection, record, ref) else None
    changed = since is not None
    return [row for who in people for row in _tell_one(connection, who, ref, now, record, org=org, changed=changed)]


def _alone(connection: Connection, record: UUID, ref: str) -> bool:
    """The subscription is told by a notification of its own, never by the one about several, because the list that one
    opens does not name it: a cause of `APART`, or a record that is in no list (`UNFINISHED`)."""
    return ref.rpartition(":")[2] in APART or connection.execute(_UNLISTED, (record,)).fetchone() is not None


def _tell_one(
    connection: Connection, person: UUID, ref: str, now: datetime, record: UUID, *, org: UUID | None, changed: bool
) -> list[Notification]:
    """The notification of one person about a subscription, or, for an admin of its organization `org`, the one about
    several (module docstring), after the ones it took the place of, which are read now: with `changed`, a new cause
    alone, also the unread one about the cause before it."""
    if org is not None:
        several = f"{SEVERAL}:{org}:{LOGINS}"
        if _unread(connection, person, several):
            return []
        found = connection.execute(_OPEN, (person, list(APART), org)).fetchall()
        if any(about != record for _notice, about in found):
            replaced = _replaced(connection, [notice for notice, _about in found], now)
            return [*replaced, *notify(connection, person, several, now)]
    before = connection.execute(_ABOUT, (person, list(APART), str(record), ref)).fetchall() if changed else []
    return [*_replaced(connection, [row[0] for row in before], now), *notify(connection, person, ref, now)]


def _replaced(connection: Connection, notices: Sequence[UUID], now: datetime) -> list[Notification]:
    """The notifications another one takes the place of, read now."""
    if not notices:
        return []
    return [rules.row(values) for values in connection.execute(_REPLACED, (now, list(notices))).fetchall()]


def recipients(connection: Connection, owner: UUID) -> list[UUID]:
    """The owner; for an organization's subscription (ADR-1892) every active admin of it, alike."""
    return _admins(connection, owner) or [owner]


def _admins(connection: Connection, owner: UUID) -> list[UUID]:
    return [UUID(str(row[0])) for row in connection.execute(_ORG_ADMINS, (owner,))]


_ORG_ADMINS = (
    "SELECT principal_id FROM hub.org_member WHERE org_id = %s AND role = 'admin' AND removed_seq IS NULL"
    " ORDER BY principal_id"
)
"""The active admins of an organization that owns a subscription; none for a user's subscription."""


def notify(connection: Connection, owner: UUID, ref: str, now: datetime) -> list[Notification]:
    """`subscription.attention` to the owner, unless the same one is still unread."""
    if _unread(connection, owner, ref):
        return []
    return rules.write_account(connection, owner, KIND, now, ref=ref)


def _unread(connection: Connection, person: UUID, ref: str) -> bool:
    found = connection.execute(
        "SELECT 1 FROM hub.notification WHERE recipient_id = %s AND kind = %s AND ref = %s AND read_at IS NULL",
        (person, KIND, ref),
    ).fetchone()
    return found is not None


def body(cause: str, blocker: str | None, since: datetime, given_up_at: datetime | None = None) -> dict[str, Any]:
    """`subscription_need` of a stored row; `given_up_at` only where the platform gave its own logins up."""
    given_up = {} if given_up_at is None else {"given_up_at": format_time(given_up_at)}
    return {"cause": cause, "blocker": blocker, "since": format_time(since), **given_up}


def of_owner(connection: Connection, owner: UUID) -> dict[UUID, dict[str, Any]]:
    """Record ID -> `subscription_need` of every row of the owner but those of a record in no list (`UNSHOWN`): after
    its new login such a row stays until the next reading and says nothing of that login."""
    rows = connection.execute(
        "SELECT credential_id, cause, blocker, since, given_up_at FROM hub.subscription_need"
        " WHERE owner_id = %s AND cause <> ALL(%s::text[])",
        (owner, list(UNSHOWN)),
    ).fetchall()
    return {UUID(str(row[0])): body(*row[1:]) for row in rows}


def of_records(connection: Connection, records: Sequence[UUID]) -> dict[UUID, dict[str, Any]]:
    """`of_owner` for the records named, whoever owns them; one statement for all, none without a record."""
    if not records:
        return {}
    rows = connection.execute(
        "SELECT credential_id, cause, blocker, since, given_up_at FROM hub.subscription_need"
        " WHERE credential_id = ANY(%s::uuid[]) AND cause <> ALL(%s::text[])",
        (list(records), list(UNSHOWN)),
    ).fetchall()
    return {UUID(str(row[0])): body(*row[1:]) for row in rows}
