"""Which subscription record served a request (ADR-103 section 1; 05-runner.md section 10.4).

The `usage` handler (`model.usage`) adds `subscription_id` to its item towards a hub whose device state has
`subscriptions.api >= 2` (`api`), so the hub can show who used how much of which subscription. Metadata only: the
record ID, never a token or a name.

A session may move to another subscription while a request of it still runs, or before the journal hands its record
over. So the record is bound to the request itself, never read from what the session runs on when the record is
processed (guest change `USAGE-SERVED-BY`):

- direct form: every delivery names the record its credential was opened from, or null for an access without one
  (`marked`, `record_of`); the gateway keeps it with that very credential and names it in the `usage` record of each
  request the credential served;
- relay form: the central relay names in its answer the record whose credential served the request, or that there is
  none (`relay.server`), because it follows the session's newest order under one grant.

`runner.session.held_records` keeps the records a session may have been served by, for as long as its row lives and
over a restart of the daemon (`note`): the one of every delivered credential, in the relay form the one of every order
this device saw. `of_request` reads a `usage` record with it:

- a named record counts when the session held it. When this device does not know the whole set - the relay form, which
  the relay resolves and whose order it may follow before this device sees it (`RELAY`, noted before the relay form
  goes out), or a session from before the set was kept - it counts as named; the hub keeps a row only for a record that
  may serve the session (`agent_hub.subscriptions.outbox`). Any other record is not taken from the guest;
- null: the access that served the request has no record. A session that runs on a subscription by now had another
  access before (an API key of its owner), so the record is not known: the hub would else count the request for the
  subscription. One that never held anything but a token file ran on nothing else;
- no field: an older guest or relay, or a request nothing was sent for. The session's record counts while it held
  exactly one and never an access without one; otherwise none is named and nothing is guessed. In the relay form none
  is named at all, because the relay may have followed an order this device does not know yet.

Where the record is not known although a subscription may have served the request, the item says so towards a hub that
takes it (`UNKNOWN_FIELD`, `takes_unknown`), so the hub stores no access kind it cannot know.

`runner.session.served_record` (the record of the session's last order) is neither written nor read any more.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from psycopg import AsyncConnection

from agent_runner.model import orders, provision
from agent_runner.model.access import Stamp
from agent_runner.model.operator import SHARED_PREFIX
from agent_runner.model.orders import Order
from agent_runner.orgs.db import session as store_session
from agent_runner.sessions.records import LocalSession
from agent_runner.subagents import guest_features

API = 2
FIELD = "subscription_id"
UNKNOWN_FIELD = "subscription_unknown"
"""The field of a `usage` item whose subscription record is not known (`contracts/outbox/objects.json`)."""
NONE, UNKNOWN, RELAY = "none", "unknown", "relay"
"""The marks of `runner.session.held_records` besides record IDs: an access without a subscription record, a record this
device cannot name, and the relay form."""
DIRECT = ("owner:", "entry:")
"""What the holder of a direct credential begins with (`access.holder_of`)."""
MAX_RECORDS = 32
"""The entries kept per session; a session that held more has an unknown set."""
_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$")


def _section(desired: Mapping[str, Any] | None) -> Mapping[str, Any]:
    found = None if desired is None else desired.get("subscriptions")
    return found if isinstance(found, Mapping) else {}


def api(desired: Mapping[str, Any] | None) -> bool:
    """The hub announces `subscriptions.api >= 2` in its device state."""
    version = _section(desired).get("api")
    return isinstance(version, int) and not isinstance(version, bool) and version >= API


def takes_unknown(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `subscription_unknown` of a `usage` item (`subscriptions.usage_unknown`)."""
    return _section(desired).get("usage_unknown") is True


def takes_parts(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `parts` of a `usage` item (`subscriptions.usage_parts`)."""
    return _section(desired).get("usage_parts") is True


def takes_cache(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `cache` of a `usage` item (`subscriptions.usage_cache`)."""
    return _section(desired).get("usage_cache") is True


def takes_run_records(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `subscription_id` of a `run_usage` item (`subscriptions.run_usage_records`)."""
    return _section(desired).get("run_usage_records") is True


def _record_id(value: object) -> str | None:
    return value if isinstance(value, str) and _UUID_RE.fullmatch(value) else None


def record_of(stamp: Stamp) -> str:
    """The subscription record the provisioning `stamp` was opened from: the one of a pool entry `sub-<record ID>`,
    else the login's own; `NONE` for a token file an earlier runner bound and an access that is no subscription,
    `UNKNOWN` for a subscription whose record the stamp does not name."""
    if stamp.access != "subscription":
        return NONE
    if stamp.operator is not None:
        name = stamp.operator[0]
        return (_record_id(name[len(SHARED_PREFIX) :]) or UNKNOWN) if name.startswith(SHARED_PREFIX) else NONE
    return _record_id(stamp.record) or UNKNOWN


async def marked(
    env: Any, session_id: str, vm_id: str | None, stamp: Stamp, body: Mapping[str, Any]
) -> Mapping[str, Any]:
    """The credential `body` of `stamp` as it is put to the guest of `vm_id`, with the record it was opened from (null:
    it has none), which is noted for the session first (`note`). As it is in the relay form, whose record the order
    names (`note_order`) - `RELAY` is noted here, so the set is not taken as whole when the answer of the delivery is
    lost -, when the record is not known, and for a guest that does not know the field (its contract is closed)."""
    if "relay" in body:
        await note(env, session_id, RELAY)
        return body
    record = record_of(stamp)
    await note(env, session_id, record)
    if record == UNKNOWN or not await guest_features.current_guest(env.db, vm_id, guest_features.SERVED_BY):
        return body
    return {**body, FIELD: None if record == NONE else record}


def _born(record: str) -> datetime:
    """When the record with the ID `record` was made: the time a UUIDv7 begins with."""
    return datetime.fromtimestamp(int(record.replace("-", "")[:12], 16) / 1000, UTC)


async def _ordered(
    conn: AsyncConnection[Any], order: Order, owner: str | None, program: str | None, before: datetime | None = None
) -> str:
    """The record the access `order` runs the session on, or a mark: the one it names, for the owner's own subscription
    the primary record of the program's family this device caches (made `before` that time, when it is given)."""
    if order.kind != "subscription":
        return NONE
    if order.subscription_id is not None:
        return _record_id(order.subscription_id) or UNKNOWN
    if order.source != orders.OWN:
        return NONE  # a token file, which only an older hub orders
    kind = provision.CREDENTIAL_KINDS.get(provision.family_of(program) or "", {}).get("subscription")
    if owner is None or kind is None:
        return UNKNOWN
    cursor = await conn.execute(
        "SELECT record #>> '{header,id}' FROM runner.credential_cache WHERE owner_id = %s AND kind = %s", (owner, kind)
    )
    row = await cursor.fetchone()
    record = None if row is None else _record_id(row[0])
    if record is None or (before is not None and _born(record) > before):
        return UNKNOWN
    return record


async def _held(conn: AsyncConnection[Any], desired: Mapping[str, Any] | None, session_id: str) -> list[str] | None:
    """What the session held (`runner.session.held_records`). A session from before the column (NULL) that still runs
    on its first access order held what that order names, and `RELAY` unless its guest is known to hold a direct
    credential (`access.holder_of`); None when its earlier records are not known."""
    cursor = await conn.execute(
        "SELECT held_records, credential_owner::text, agent_program, created_at, held_holder"
        " FROM runner.session WHERE id = %s",
        (session_id,),
    )
    row = await cursor.fetchone()
    if row is None:
        return None
    if row[0] is not None:
        return list(row[0])
    order = orders.listed(desired).get(session_id)
    if order is None or order.seq != 1:
        return None
    first = await _ordered(conn, order, row[1], row[2] or provision.FIRST_PROGRAM, before=row[3])
    if first == UNKNOWN:
        return None
    return [first] if row[4] is not None and row[4].startswith(DIRECT) else [first, RELAY]


async def _note(conn: AsyncConnection[Any], desired: Mapping[str, Any] | None, session_id: str, *held: str) -> None:
    known = await _held(conn, desired, session_id)
    found = [UNKNOWN] if known is None else known
    found = [*found, *(value for value in held if value not in found)]
    if len(found) > MAX_RECORDS:
        found = [*(known or [])[:MAX_RECORDS], UNKNOWN, *({RELAY} & set(found))]
    await conn.execute(
        "UPDATE runner.session SET held_records = %s::text[] WHERE id = %s"
        " AND held_records IS DISTINCT FROM %s::text[]",
        (found, session_id, found),
    )


async def note(env: Any, session_id: str, *held: str) -> None:
    """Add `held` - a record ID or a mark - to what the session held, before the credential goes out: whatever becomes
    of the delivery, the guest may have served requests with it."""
    async with store_session(env.context.pool) as conn:
        await _note(conn, env.desired, session_id, *held)


async def note_order(env: Any, session_id: str, owner: str | None, order: Order, *, program: str | None) -> None:
    """`note` for a session in the relay form: the record its access `order` runs it on. This device opens nothing
    there, and the relay may follow an order before this device sees it, so the set is never whole (`RELAY`)."""
    async with store_session(env.context.pool) as conn:
        record = await _ordered(conn, order, owner, program or provision.FIRST_PROGRAM)
        await _note(conn, env.desired, session_id, record, RELAY)


def attributed(body: Mapping[str, Any], held: list[str] | None, access: str | None) -> tuple[str | None, bool]:
    """`(record, known)` of the `usage` record `body` of a session that `held` these records (None: not known) and runs
    on the access kind `access` now (module docstring). `known` false: a subscription this device cannot name may have
    served the request, whatever the session runs on now."""
    names = set(held or ()) - {RELAY}
    if FIELD in body:
        if body[FIELD] is None:
            return None, access != "subscription" or names == {NONE}
        record = _record_id(body[FIELD])
        if record is None:
            return None, False
        whole = held is not None and UNKNOWN not in held and RELAY not in held
        return (None, False) if whole and held is not None and record not in held else (record, True)
    if RELAY in (held or ()):  # the relay may be ahead of this device; the platform's own access never changes in place
        return None, access == "platform" and names <= {NONE}
    if len(names) == 1:
        [only] = names
        if only != UNKNOWN:
            return (None, True) if only == NONE else (only, True)
    # an empty set: nothing was delivered yet, so only the session's own access can say anything
    return None, held is not None and not names and access != "subscription"


async def of_request(
    conn: AsyncConnection[Any], desired: Mapping[str, Any] | None, session: LocalSession, body: Mapping[str, Any]
) -> dict[str, Any]:
    """The fields of the `usage` item of `session` that say which subscription served the request of the `usage` record
    `body` (module docstring)."""
    record, known = attributed(body, await _held(conn, desired, session.id), session.model_access)
    found: dict[str, Any] = {FIELD: record}
    if not known and takes_unknown(desired):
        found[UNKNOWN_FIELD] = True
    return found
