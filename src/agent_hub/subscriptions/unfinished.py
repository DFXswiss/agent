"""Subscription records that are no subscription (ADR-1892 section 6e, addition of 2026-12-27): a login that never
completed, and a record from before whose account nobody can name. No list, count or figure holds one.

The hub opens no record, so the device that measures its owner says what it is (`agent_runner.quota.need`):

- `INCOMPLETE`: the record holds no login, and nothing one left. Nothing of it can be used or shown, so it is in no
  list from the report on. The device says only that; the hub decides when its login can not complete any more: once
  the stored version is `LOGIN` old by the hub's own time, the job `subscriptions.unfinished` removes the record
  (`remove`), with the audit row of every removal of a record (`credential.delete`, the hub as actor). The report names
  the version of the record the device opened and counts for that version alone: a login stored meanwhile stays. One
  stored again under the same ID and version stays as well, whatever a device reports: a runner that did not read the
  record again judges its copy of the one before. No removal rests on the time a device names, whose clock may have run
  ahead then: the job checks under its lock again what the hub itself knows (`need.standing`) - the kept report names
  the stored version, so the hub received it after the last write; no record of the ID was removed before; and no
  reading of the record worked. It also waits for a report more than `need.SKEW` later than the last write. The device
  repeats its report (`agent_runner.quota.need.REPEAT_S`), so a login that really never completed gets such a one.
  Each pass first ends the reports that do not stand any more (`need.STALE`), so that their records are listed again.
- `ADDRESS_UNKNOWN`: nobody names the account of the record. It stays, and a login that works serves its sessions; its
  owner is told to log it in again (`subscription.attention`), and that login stores the address. One whose login has
  ended keeps the need of its token instead and is never removed either.

`UNFINISHED` is the rule as an SQL condition over a record `c`. A record from before that has no address yet and needs a
person is out of every list at once, before its device had its first round: with the address of its body stored it is
listed again. Neither cause is a need an answer names (`CAUSES`), since no answer holds such a record.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

import psycopg

from agent_hub.credentials import notices, records
from agent_hub.db.pool import transaction
from agent_hub.models import candidate_rows, pending
from agent_hub.sessions.effects import Effects
from agent_hub.subscriptions import addresses, need
from agent_hub.subscriptions.outcomes import INCOMPLETE

Connection = psycopg.Connection[Any]
LOG = logging.getLogger("agent_hub")
LOGIN = timedelta(minutes=30)
"""How long after its record was stored a login may still complete: twice the 15 minutes a login request lives. A client
from before writes the record first, and it never loses the record while that login runs."""
MOST = 50
"""The most records one pass removes, each in its own transaction; the next pass takes the rest."""
_REPORTED = (
    f"n.cause = '{INCOMPLETE}' AND n.record_version = c.version AND c.updated_at <= %(before)s"
    f" AND n.fetched_at > c.updated_at + %(skew)s AND {need.standing('n.fetched_at')}"
)
FOUND = (
    "SELECT n.credential_id FROM hub.subscription_need n JOIN hub.credential c ON c.id = n.credential_id"
    f" WHERE {_REPORTED} ORDER BY n.credential_id LIMIT %(most)s"
)
"""The records to remove, by the partial index `subscription_need_incomplete`."""
LOCK = "SELECT 1 FROM hub.credential WHERE id = %s FOR UPDATE"
"""Before `STILL`, a statement of its own: that one then sees every reading and report committed until the lock."""
STILL = (
    "SELECT 1 FROM hub.subscription_need n JOIN hub.credential c ON c.id = n.credential_id"
    f" WHERE n.credential_id = %(id)s AND {_REPORTED}"
)


def _names(now: datetime) -> dict[str, Any]:
    """The parameters of `_REPORTED`."""
    return {"before": now - LOGIN, "skew": need.SKEW, "latest": now + need.SKEW}


def _remove(context: Any, record: UUID) -> bool:
    """Remove the record while it is still unfinished under its owner's lock (module docstring), like its owner's own
    removal: the addresses end, the devices are told and the sessions on it are decided again."""
    effects, now = Effects(), context.clock()
    with transaction(context.pool) as connection:
        identity = records.load_subscription(connection, record)
        if identity is None:
            return False
        records.lock_owner(connection, identity.owner.id, identity.owner.kind)
        connection.execute(LOCK, (record,))
        if connection.execute(STILL, {**_names(now), "id": record}).fetchone() is None:
            return False
        change = records.delete_identity(
            connection, identity, actor=None, now=now, root_key=context.config.platform_root_key
        )
        addresses.clear(connection, record, now)
        own = identity.primary and identity.owner.kind == records.USER
        named = None if own else record
        pending.credential(connection, effects, identity.owner.id, identity.kind, now, record=named, removed=own)
    candidate_rows.moved(record=record)
    notices.hint_devices(change.devices, identity.owner.id)
    effects.flush()
    LOG.warning("subscription_unfinished_removed record=%s kind=%s", record, identity.kind)
    return True


def remove(context: Any) -> int:
    """One pass of the job `subscriptions.unfinished`; the number of records removed. A record that is listed again is
    announced like a written one, so the lists and the number of the waiting ones follow at once (ADR-4753)."""
    names = {**_names(context.clock()), "most": MOST}
    with transaction(context.pool) as connection:
        listed = [UUID(str(row[0])) for row in connection.execute(need.STALE).fetchall()]
        found = [UUID(str(row[0])) for row in connection.execute(FOUND, names).fetchall()]
    for record in listed:
        candidate_rows.moved(record=record)
    return sum(_remove(context, record) for record in found)
