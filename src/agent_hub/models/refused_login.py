"""A login the model provider refused: when a session may go on, and who is told (ADR-4686).

A turn that ended with `model_authentication_failed` ran on an access whose login the provider refused. No wait helps
it: it goes on once the session has an access that works.

- `renewed(connection, session, stopped_at, now)`: the session's current order names an access without a wait that no
  `blocked` limit holds, and something changed since the stop: the hub made the order after it (another access the task
  may use, chosen by the unchanged rules of `agent_hub.models.access`), or the login of the access was written after it.
  A login written up to `limits.REACH` before the stop counts too: the refused request may still have carried the former
  token. All kinds of access are read alike - an own subscription, one of the organization, an own API key.
- `tell(connection, stop, now, waited=...)`: one account-level notification `subscription.attention` (cause
  `provider_refused`) to the person who can renew the login - the owner of the record, for an organization's one its
  admins (`agent_hub.subscriptions.need.recipients`) -, however many tasks wait for it: none while one is unread or was
  written since the login's last write. It is sent once the hub counts the access as `blocked`, or, when it does not,
  once the stop has `waited` for the runner's own renewal and the login is still the refused one: a request that crossed
  an automatic renewal tells nobody. None (instead of rows) for an access without a subscription record: the caller then
  notifies the task's owner once per workgroup (`agent_hub.notifications.rules.attention_rule`).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.credentials.records import LOGGED_IN
from agent_hub.models import access, limits
from agent_hub.notifications.rules import Notification, write_account
from agent_hub.sessions.derive import MODEL_STOPS
from agent_hub.subscription_kinds import SUBSCRIPTION_KINDS
from agent_hub.subscriptions import need
from agent_hub.subscriptions.store import MANUAL, PROVIDER_REFUSED

Connection = psycopg.Connection[Any]
REASON = MODEL_STOPS["authentication_failed"]
NOTICE_LOCK = 742184686
"""Namespace of the advisory lock per notice (`tell`): two writers of the same notice write one."""
_COLUMNS = (
    "SELECT {order}.kind, {order}.source, {waits}, {order}.decided_at, "
    + limits.ACCESS_KEY.replace("{key}", "{order}.{column}")
    + ", NULLIF(COALESCE(psc.provider_family, pc.provider_family), 'claude'), s.owner_id"
)
_JOINS = " JOIN hub.session s ON s.id = {order}.session_id JOIN hub.device d ON d.id = s.device_id" + limits.PROGRAM_JOIN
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
_RECORD = f"SELECT c.id, c.owner_id, c.kind, c.updated_at, {LOGGED_IN} FROM hub.credential c WHERE "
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
    family: str | None
    owner: UUID


@dataclass(frozen=True)
class Record:
    """The stored login an order ran on."""

    id: UUID
    owner: UUID
    kind: str
    updated_at: datetime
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


def record_of(connection: Connection, order: Order) -> Record | None:
    """The stored login of the access of `order`; None for one no record of a person or an organization serves."""
    if order.key is not None and limits.RECORD_RE.fullmatch(order.key):
        row = connection.execute(_RECORD + "c.id = %s::uuid", (order.key,)).fetchone()
    elif order.source == access.OWN and order.kind in access.CREDENTIAL:
        kind = access.CREDENTIAL[order.kind] if order.family is None else f"{order.family}_{order.kind}"
        row = connection.execute(
            _RECORD + "c.owner_id = %s AND c.kind = %s ORDER BY c.is_primary DESC, c.updated_at DESC LIMIT 1",
            (order.owner, kind),
        ).fetchone()
    else:
        return None
    return None if row is None else Record(*row)


def _blocked(connection: Connection, order: Order, now: datetime) -> bool:
    held = None if order.key is None else limits.of(connection, order.key, now)
    return held is not None and held.kind == limits.BLOCKED


def renewed(connection: Connection, session: UUID, stopped_at: datetime, now: datetime) -> bool:
    """The session has an access that may work again since the stop (module docstring)."""
    row = connection.execute(_CURRENT, (session,)).fetchone()
    order = None if row is None else Order(*row)
    if order is None or order.kind is None or order.waits or _blocked(connection, order, now):
        return False
    if order.decided_at > stopped_at:
        return True
    record = record_of(connection, order)
    return record is not None and record.logged_in and record.updated_at > stopped_at - limits.REACH


_TOLD = (
    "SELECT 1 FROM hub.notification WHERE recipient_id = %s AND kind = %s AND ref = %s"
    " AND (read_at IS NULL OR created_at >= %s) LIMIT 1"
)


def tell(connection: Connection, stop: Stop, now: datetime, *, waited: bool) -> list[Notification] | None:
    """The notifications written for the refused login of `stop` (module docstring)."""
    row = connection.execute(_AT_STOP, (stop.session, stop.at)).fetchone()
    order = None if row is None else Order(*row)
    record = None if order is None else record_of(connection, order)
    if order is None or record is None or record.kind not in SUBSCRIPTION_KINDS:
        return None
    if not _blocked(connection, order, now) and (not waited or record.updated_at > stop.at):
        return []
    ref = f"{MANUAL}:{record.id}:{PROVIDER_REFUSED}"
    connection.execute("SELECT pg_advisory_xact_lock(%s, hashtext(%s))", (NOTICE_LOCK, ref))
    written: list[Notification] = []
    for person in need.recipients(connection, record.owner):
        if connection.execute(_TOLD, (person, need.KIND, ref, record.updated_at)).fetchone() is None:
            written += write_account(connection, person, need.KIND, now, ref=ref)
    return written
