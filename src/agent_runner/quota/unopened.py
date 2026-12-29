"""A record the hub elected this device to read that does not open here (05-runner.md section 10.6, ADR-1027 section 2).

One failure is no fact: the key of a new version may only arrive with the next synchronisation. A record that still does
not open `AFTER_S` after its first failure is reported once per `AGAIN_S` (`quota` item with `unopened`, its version),
so the hub can elect a device that opens it (`agent_hub.usage.polling`). Every poller of the task `quota` reports the
same way, for the subscriptions of either agent program. Nothing towards a hub that does not take it
(`claims.announced`).
The first failure is kept while the login stays, also when the duty moves away and comes back: a device that still
fails says so at its first try.

A record the device refuses while it fetches it (an author it does not know, a signature that does not verify) is never
cached, so no reading fails on it. Each such fetch counts as a failure as well (`refused`), also while a former login is
cached and still opens.

The failures belong to one login: the record's ID, its version and its signature (`subscriptions.Login`). A record
removed and stored again has the same ID and may have the same version, or a lower one, and has not failed yet. The
signature of a refused record is not proven. It need not be: it is only compared, never trusted. The same one is the
same record, another one is another record, and a record without any differs from every record that has one. Whoever
could store such a record at the hub reaches no more with it than a longer wait for the report about that record. While
the hub's last answer for a record stands refused, that answer is what the hub holds: what is cached under its ID is
the login before it, and neither its failures nor its opening say anything about the refused one.

The cause `unopened` of `quota.outcome` is another word: it tells the hub at the first failure why a reading is missing,
and the hub shows it with the record. It names no version and moves no duty.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

from agent_runner.credentials import cache
from agent_runner.credentials.subscriptions import Login, State
from agent_runner.orgs.db import session as store_session
from agent_runner.quota import claims
from agent_runner.sessions.records import time_text
from agent_runner.subscription_kinds import SUBSCRIPTION_KINDS
from agent_runner.sync.runtime import runtime

ATTRIBUTE = "quota_unopened"
AFTER_S = 300.0
AGAIN_S = 3600.0
"""As long as the hub counts a report (`agent_hub.usage.polling.UNOPENED_S`)."""


@dataclass
class Failing:
    state: State
    """The version and the signature of the login that does not open."""
    since: float
    sent: float = float("-inf")


def _failing(context: Any) -> dict[str, Failing]:
    """Record ID -> its failures on this device (one map per daemon)."""
    found = getattr(context, ATTRIBUTE, None)
    if isinstance(found, dict):
        return found
    made: dict[str, Failing] = {}
    setattr(context, ATTRIBUTE, made)
    return made


def _former(context: Any, login: Login) -> bool:
    """The hub's last answer for the record of `login` was refused, and it was another login (module docstring)."""
    standing = [found for found in cache.refused(context).values() if found.id == login[0]]
    return any((found.id, found.version, found.sig) != login for found in standing)


def opened(context: Any, login: Login) -> None:
    """The record opened as `login`: its failures up to that version say nothing any more."""
    failing = _failing(context)
    known = failing.get(login[0])
    if known is not None and known.state[0] <= login[1] and not _former(context, login):
        del failing[login[0]]


def forget(context: Any, record_id: str) -> None:
    """Another login was stored under the ID of a removed record (`replaced`): it has not failed yet."""
    _failing(context).pop(record_id, None)


async def refused(context: Any, desired: Mapping[str, Any] | None, owners: Collection[str], now: float) -> None:
    """Count the fetches since the last round whose record this device refused (`cache.refused`), of the `owners` the
    hub names it for (module docstring); only subscription logins, as the hub elects nobody for another kind."""
    for (_, kind), found in list(cache.refused(context).items()):
        if kind in SUBSCRIPTION_KINDS and found.owner in owners and not found.counted:
            found.counted = True
            await _count(context, desired, found.owner, (found.id, found.version, found.sig), now)


async def failed(context: Any, desired: Mapping[str, Any] | None, *, owner: str, login: Login, now: float) -> None:
    """The cached record did not open as `login`; reported when it is due (module docstring)."""
    known = _failing(context).get(login[0])
    if known is not None and known.state[0] > login[1]:
        return  # the newer one fails already, and the hub counts nothing of an older one
    if not _former(context, login):
        await _count(context, desired, owner, login, now)


async def _count(context: Any, desired: Mapping[str, Any] | None, owner: str, login: Login, now: float) -> None:
    """One failure of `login`, the one the hub holds; another one than before has its own first failure."""
    record_id, version, sig = login
    failing = _failing(context)
    known = failing.get(record_id)
    if known is None or known.state != (version, sig):
        known = failing[record_id] = Failing((version, sig), now)
    sync = runtime(context)
    if sync is None or not claims.announced(desired) or now - known.since < AFTER_S or now - known.sent < AGAIN_S:
        return
    item = {"owner_id": owner, "subscription_id": record_id, "unopened": version, "fetched_at": time_text(now)}
    async with store_session(context.pool) as conn, conn.transaction():
        await sync.enqueue(conn, "quota", item)
    known.sent = now
    sync.pusher.notify()
    context.log.write(f"runner.quota record_unopened id={record_id} version={version}\n")
    context.log.flush()
