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

A refused fetch counts with the time it began, not with the later time of counting: the hub compares a report with the
time the record was stored, and a login stored in between has not failed. A report goes only while what it says stands
(`_count`): the refusal was not superseded by a later fetch of the record, under its owner or by its ID
(`cache.answered`), and the login that did not open is still the one in the copy that was read, with no newer one in the
other copy of the record (`subscriptions.stands`).

The cause `unopened` of `quota.outcome` is another word: it tells the hub at the first failure why a reading is missing,
and the hub shows it with the record. It names no version and moves no duty.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any

from agent_runner.credentials import cache, subscriptions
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
    """The record opened as `login`, and no other login of it stands refused: its failures are over, also those of a
    higher version, which a record that was removed and stored again had before."""
    if not _former(context, login):
        _failing(context).pop(login[0], None)


def forget(context: Any, record_id: str) -> None:
    """Another login was stored under the ID of a removed record (`replaced`): it has not failed yet."""
    _failing(context).pop(record_id, None)


async def refused(context: Any, desired: Mapping[str, Any] | None, owners: Collection[str], now: float) -> None:
    """Count the fetches since the last round whose record this device refused (`cache.refused`), of the `owners` the
    hub names it for (module docstring); only subscription logins, as the hub elects nobody for another kind."""
    for key, found in list(cache.refused(context).items()):
        if key[1] not in SUBSCRIPTION_KINDS or found.owner not in owners or found.counted:
            continue
        login = (found.id, found.version, found.sig)
        if not _refused(context, login):
            continue  # superseded while the ones before it were reported
        found.counted = True
        await _count(context, desired, found.owner, login, at=_began(context, found, now), primary=None)


def _began(context: Any, found: cache.Refusal, now: float) -> float:
    """The time the refused fetch began, on the clock of the round (`now`)."""
    sync = runtime(context)
    return now if sync is None or found.at is None else now - max(0.0, sync.wall() - found.at)


def _refused(context: Any, login: Login) -> bool:
    """`login` still stands refused, under its owner or by its ID."""
    return any((found.id, found.version, found.sig) == login for found in cache.refused(context).values())


async def failed(
    context: Any, desired: Mapping[str, Any] | None, *, owner: str, login: Login, primary: bool, now: float
) -> None:
    """The cached record did not open as `login`, read under its owner (`primary`) or by its ID; reported when it is due
    (module docstring). Nothing of one the hub answered another login after, which is refused here."""
    if not _former(context, login):
        await _count(context, desired, owner, login, at=now, primary=primary)


async def _count(
    context: Any, desired: Mapping[str, Any] | None, owner: str, login: Login, *, at: float, primary: bool | None
) -> None:
    """One failure of `login`, the one the hub holds, at the time `at`: of the opening of the copy under its owner
    (`primary`) or by its ID, None: of its fetch. Another login than before has its own first failure. Nothing is
    reported, and the failure is forgotten, once it does not stand any more when its report is stored (module
    docstring)."""
    record_id, version, sig = login
    failing = _failing(context)
    known = failing.get(record_id)
    if known is None or known.state != (version, sig):
        known = failing[record_id] = Failing((version, sig), at)
    sync = runtime(context)
    if sync is None or not claims.announced(desired) or at - known.since < AFTER_S or at - known.sent < AGAIN_S:
        return
    item = {"owner_id": owner, "subscription_id": record_id, "unopened": version, "fetched_at": time_text(at)}
    async with store_session(context.pool) as conn, conn.transaction():
        if primary is None:
            stands = _refused(context, login)
        else:  # the cached rows stay as they are until the end of the transaction (`subscriptions.stands`)
            cached = await subscriptions.stands(conn, owner, login, primary=primary)
            stands = cached and not _former(context, login)
        if stands:
            await sync.enqueue(conn, "quota", item)
    if not stands:
        if failing.get(record_id) is known:
            del failing[record_id]
        return
    known.sent = at
    sync.pusher.notify()
    context.log.write(f"runner.quota record_unopened id={record_id} version={version}\n")
    context.log.flush()
