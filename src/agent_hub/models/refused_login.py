"""A login the model provider refused: when a session may go on, and who is told (ADR-4686).

A turn that ended with `model_authentication_failed` ran on an access whose login the provider refused. No wait helps
it: it goes on once the session has an access that works.

- `renewed(connection, session, stopped_at, now)`: the session's current order names an access without a wait that no
  `blocked` limit holds, and something changed since the stop: the hub ordered another access after it (one the task
  may use, chosen by the unchanged rules of `agent_hub.models.access`), the login of the access was written after it, or
  a `blocked` limit of the access ended after it, because a reading or an answered request showed that it works. A
  login written up to `limits.REACH` before the stop counts too: the refused request may still have carried the former
  token. A write that keeps the login - a new name, a new key, a transfer - is no renewal
  (`agent_hub.credentials.records.LOGIN_AT`), nor is a new order for the same record. An own access names no record, so
  the refused one is the one its owner had marked at the stop (`_MARKED_AT`): another one that took its place since is
  another login. All kinds of access are read alike - an own subscription, one of the organization, an own API key.
- `tell(connection, stop, now, waited=...)`: one account-level notification `subscription.attention` (cause
  `provider_refused`) to the person who can renew the login - the owner of the record, for an organization's one its
  admins (`agent_hub.subscriptions.need.recipients`) -, however many tasks wait for it: none while one was written since
  the login became usable last (`_works_since`), read or not; an unread one from before is marked read and returned
  before the new one. It is sent once the
  hub counts the access as `blocked`, or, when it does not, once the stop has `waited` for the runner's own renewal and
  the login is still the refused one: a request that crossed an automatic renewal tells nobody. None (instead of rows)
  for an access without a subscription record: the caller then notifies the task's owner once per workgroup
  (`agent_hub.notifications.rules.attention_rule`).
- `close(connection, now)`: the unread notices of a login that became usable after them and that no `blocked` limit
  holds are marked read, because nobody has to do anything any more. `agent_hub.sessions.model_wake.logins` does it
  after every change of an access and every 300 seconds, and publishes them after its commit like every other row
  (`agent_hub.notifications.rules.publish_rows`): their frames carry `read_at` and the recipient's count, so an open
  page ends the notice at once.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.credentials.records import LOGGED_IN, LOGIN_AT, load_subscription
from agent_hub.models import access, limits
from agent_hub.notifications.rules import COLUMNS, Notification, row, write_account
from agent_hub.sessions.derive import MODEL_STOPS
from agent_hub.subscription_kinds import BY_FAMILY, SUBSCRIPTION_KINDS
from agent_hub.subscriptions import need
from agent_hub.subscriptions.store import MANUAL, PROVIDER_REFUSED, access_keys

Connection = psycopg.Connection[Any]
REASON = MODEL_STOPS["authentication_failed"]
NOTICE_LOCK = 742184686
"""Namespace of the advisory lock per notice (`tell`): two writers of the same notice write one."""
_COLUMNS = (
    "SELECT {order}.kind, {order}.source, {waits}, {order}.decided_at, "
    + limits.ACCESS_KEY.replace("{key}", "{order}.{column}")
    + ", COALESCE(psc.provider_family, pc.provider_family, 'claude'), s.owner_id"
)
_JOINS = (
    " JOIN hub.session s ON s.id = {order}.session_id JOIN hub.device d ON d.id = s.device_id" + limits.PROGRAM_JOIN
)
_CURRENT = (
    _COLUMNS.format(order="a", column="key", waits="a.wait IS NOT NULL")
    + " FROM hub.session_access a"
    + _JOINS.format(order="a")
    + " WHERE a.session_id = %s"
)
"""The session's current order."""
_AT_STOP = (
    _COLUMNS.format(order="o", column="chosen", waits="o.wait IS NOT NULL")
    + " FROM hub.access_decision o"
    + _JOINS.format(order="o")
    + " WHERE o.session_id = %s AND o.decided_at <= %s ORDER BY o.decided_at DESC, o.seq DESC LIMIT 1"
)
"""The order in effect when the provider refused the session, as `agent_hub.models.limits._IN_EFFECT` reads it."""
_RECORD = f"SELECT c.id, c.owner_id, c.kind, {LOGIN_AT}, {LOGGED_IN} FROM hub.credential c WHERE "
_STOP = (
    "SELECT q.id, x.received_at FROM hub.task t JOIN hub.session q ON q.task_id = t.id"
    " CROSS JOIN LATERAL (SELECT n.state, n.reason, n.received_at FROM hub.session_transition n"
    " WHERE n.session_id = q.id AND (n.state = 'working' OR n.state = 'idle' AND n.reason IS NOT NULL)"
    " ORDER BY n.seq DESC LIMIT 1) x"
    " WHERE t.id = %s AND t.state = 'idle' AND t.state_reason = %s AND q.state IN ('idle', 'suspended')"
    " AND x.state = 'idle' AND x.reason = t.state_reason ORDER BY x.received_at DESC, q.id DESC LIMIT 1"
)


@dataclass(frozen=True)
class Order:
    """An access order of a session as this module reads it."""

    kind: str | None
    source: str | None
    waits: bool
    decided_at: datetime
    key: str | None
    family: str
    owner: UUID


@dataclass(frozen=True)
class Record:
    """The stored login an order ran on."""

    id: UUID
    owner: UUID
    kind: str
    login_at: datetime
    logged_in: bool


@dataclass(frozen=True)
class Stop:
    """A session's turn that ended with a refused login, and when the hub received it."""

    session: UUID
    at: datetime


def stop_of(connection: Connection, task_id: UUID) -> Stop | None:
    """The refused login an idle task stands still for; None for every other task."""
    found = connection.execute(_STOP, (task_id, REASON)).fetchone()
    return None if found is None else Stop(*found)


_MARKED_AT = (
    "WITH kept AS MATERIALIZED (SELECT (h.row_key ->> 'id')::uuid AS id, h.old_values AS was, h.changed_at"
    " FROM hub.row_history h WHERE h.sel_id = %(owner)s AND h.table_name = 'credential'"
    " AND (h.op = 'delete' OR h.old_values ->> 'owner_id' IS NOT NULL OR h.old_values ->> 'is_primary' = 'true')"
    " AND h.changed_at > %(at)s) SELECT k.id FROM kept k LEFT JOIN hub.credential c ON c.id = k.id"
    " WHERE COALESCE(k.was ->> 'kind', c.kind) = %(kind)s"
    " AND COALESCE(k.was ->> 'is_primary', c.is_primary::text) = 'true' ORDER BY k.changed_at LIMIT 1"
)
"""The owner's marked record of a kind at a time, when it was removed, moved to another owner or lost its mark since:
the first such change after it. An update keeps only what it changed, so the record as it is now says the rest. The
third line is the condition of the index `row_history_credential_former`, word for word, which holds no row of a
renewal; the rows are found before they are ordered (`agent_hub.subscriptions.outcomes.KEPT_COPY`)."""


def record_of(connection: Connection, order: Order, at: datetime | None = None) -> Record | None:
    """The stored login of the access of `order`; None for one no record of a person or an organization serves. An own
    access names no record but the one its owner marked: the present one, or with `at` the one marked then
    (`_MARKED_AT`) - None once that one is removed, never another record of the owner."""
    if order.key is not None and limits.RECORD_RE.fullmatch(order.key):
        row = connection.execute(_RECORD + "c.id = %s::uuid", (order.key,)).fetchone()
    elif order.source == access.OWN and order.family in BY_FAMILY:
        entry = BY_FAMILY[order.family]
        kind = entry.kind if order.kind == "subscription" else entry.api_key_kind
        names = {"owner": order.owner, "kind": kind, "at": at}
        former = None if at is None else connection.execute(_MARKED_AT, names).fetchone()
        if former is not None:
            row = connection.execute(_RECORD + "c.id = %s", former).fetchone()
        else:
            row = connection.execute(
                _RECORD + "c.owner_id = %(owner)s AND c.kind = %(kind)s AND c.is_primary", names
            ).fetchone()
    else:
        return None
    return None if row is None else Record(*row)


def _blocked(connection: Connection, order: Order, now: datetime) -> bool:
    held = None if order.key is None else limits.of(connection, order.key, now)
    return held is not None and held.kind == limits.BLOCKED


def _order_at(connection: Connection, session: UUID, at: datetime) -> Order | None:
    """The order the session had at `at` (`_AT_STOP`)."""
    row = connection.execute(_AT_STOP, (session, at)).fetchone()
    return None if row is None else Order(*row)


def renewed(connection: Connection, session: UUID, stopped_at: datetime, now: datetime) -> bool:
    """The session has an access that may work again since the stop (module docstring)."""
    row = connection.execute(_CURRENT, (session,)).fetchone()
    order = None if row is None else Order(*row)
    if order is None or order.kind is None or order.waits or _blocked(connection, order, now):
        return False
    record = record_of(connection, order)
    again = order.decided_at > stopped_at
    if record is None:
        return again
    former = _order_at(connection, session, stopped_at) if again else order
    refused = None if former is None else record_of(connection, former, stopped_at)
    if refused is None or record.id != refused.id:  # the refused one may be removed or moved since
        return again or record.logged_in
    if not record.logged_in:
        return False
    return (
        record.login_at > stopped_at - limits.REACH
        or _works_since(connection, [order.key] if order.key else [], record) > stopped_at
    )


_SHOWN = (limits.ENDED_BY_READING, limits.ENDED_BY_SUCCESS)
"""The ends of a `blocked` limit that show that the login works; a new version of the record alone shows nothing."""
_UNBLOCKED = (
    "SELECT max(ended_at) FROM hub.access_limit WHERE access_key = ANY(%s) AND kind = %s AND ended_by = ANY(%s)"
)


def _works_since(connection: Connection, keys: list[str], record: Record) -> datetime:
    """The newest fact that made the login of `record` usable: its writing (`Record.login_at`), or the end of a
    `blocked` limit of one of its access keys by a reading or an answered request (`_SHOWN`)."""
    ((ended,),) = connection.execute(_UNBLOCKED, (keys, limits.BLOCKED, list(_SHOWN))).fetchall()
    return record.login_at if ended is None else max(record.login_at, ended)


def _keys(connection: Connection, record: Record) -> list[str]:
    """The access keys the limits of a subscription record are kept under."""
    identity = load_subscription(connection, record.id)
    return [] if identity is None else access_keys(identity)


_TOLD = "SELECT 1 FROM hub.notification WHERE recipient_id = %s AND kind = %s AND ref = %s AND created_at >= %s LIMIT 1"
_REPLACED = (
    "UPDATE hub.notification SET read_at = %s WHERE recipient_id = %s AND kind = %s AND ref = %s AND read_at IS NULL"
    f" RETURNING {COLUMNS}"
)
OPEN_SQL = (
    "SELECT id, ref, created_at FROM hub.notification WHERE kind = %s AND ref LIKE %s AND read_at IS NULL"
    " ORDER BY created_at DESC, id DESC LIMIT %s"
)
"""The unread notices of refused logins, from the index `notification_kind_ref`."""
OPEN_LIMIT = 200
"""The newest unread notices one `close` reads. Older ones stay unread until newer ones are read or closed: a login has
at most one unread notice per recipient (`tell`), so this takes more than 200 refused logins and recipients at once."""
_CLOSE = f"UPDATE hub.notification SET read_at = %s WHERE id = ANY(%s::uuid[]) AND read_at IS NULL RETURNING {COLUMNS}"


def tell(connection: Connection, stop: Stop, now: datetime, *, waited: bool) -> list[Notification] | None:
    """The notifications written for the refused login of `stop`, each after the ones it replaced, which are read now
    (module docstring)."""
    order = _order_at(connection, stop.session, stop.at)
    record = None if order is None else record_of(connection, order, stop.at)
    if order is None or record is None or record.kind not in SUBSCRIPTION_KINDS:
        return None
    since = _works_since(connection, _keys(connection, record), record)
    if not _blocked(connection, order, now) and (not waited or since > stop.at):
        return []
    ref = f"{MANUAL}:{record.id}:{PROVIDER_REFUSED}"
    connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (NOTICE_LOCK, ref))
    written: list[Notification] = []
    for person in need.recipients(connection, record.owner):
        if connection.execute(_TOLD, (person, need.KIND, ref, since)).fetchone() is None:
            # one of the former login says nothing now
            written += [row(found) for found in connection.execute(_REPLACED, (now, person, need.KIND, ref)).fetchall()]
            written += write_account(connection, person, need.KIND, now, ref=ref)
    return written


def close(connection: Connection, now: datetime) -> list[Notification]:
    """Mark the unread notices of the logins that work again as read (module docstring); the rows, for
    `publish_rows` after the commit."""
    found = connection.execute(OPEN_SQL, (need.KIND, f"{MANUAL}:%:{PROVIDER_REFUSED}", OPEN_LIMIT)).fetchall()
    if not found:
        return []
    told: dict[UUID, list[tuple[UUID, datetime]]] = {}
    for notice, ref, created_at in found:
        told.setdefault(UUID(ref.split(":")[1]), []).append((notice, created_at))
    ended: list[UUID] = []
    for values in connection.execute(_RECORD + "c.id = ANY(%s::uuid[])", (list(told),)).fetchall():
        record = Record(*values)
        keys = _keys(connection, record)
        held = limits.states(connection, keys, now).values()
        if not record.logged_in or any(limit.kind == limits.BLOCKED for limit in held):
            continue
        since = _works_since(connection, keys, record)
        ended += [notice for notice, created_at in told[record.id] if created_at < since]
    return [row(values) for values in connection.execute(_CLOSE, (now, ended)).fetchall()] if ended else []
