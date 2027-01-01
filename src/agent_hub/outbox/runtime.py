"""What the `runtime` items of one push share (rule E-87, ADR-1191): read once per push, before any
item runs.

A runner's meter sends one `runtime` item per holder of every running VM and up to 120 s
(`agent_runner.billing.meter`), one of an older version all holders in one push every 5 s. Each item used to read its
session, the device's class and the price of each resource, and to write each counter row and hour row, in statements
of its own under the scope head of the workgroup: 15 per item. Now `prepare_sent` reads the sessions, the device's row
and the market prices for all of them, and what they consumed is written together at the end of the push
(`ItemContext.together`, `agent_hub.consumption.outbox.write`).

- The three reads go out in one pipeline behind the lock of the device's stream row
  (`agent_hub.outbox.process._position`): they lock nothing, and the server runs each one with its own snapshot once
  the lock before it is held, as when the hub sent them after the lock's answer.
- A session's organization, workgroup and task never change, so an ID read before the items run stays right; a
  session `prepare_sent` did not find is looked up again by its item. Whether the device serves the organization is
  still judged when the item runs (`agent_hub.billing.outbox.served_session`).
- The market prices are append-only and never start in the past, so an entry added meanwhile starts after every
  interval that has ended.
- On a platform device whose VMs are charged a second pipeline reads what the charges need, once the device's row and
  the sessions are known (`agent_hub.billing.charges.read`), and the charges are written together as well.
- `PushContext.quiet` names the items whose chain runs no statement of its own (`_quiet`): they need no savepoint.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from uuid import UUID

from agent_hub import vm_size
from agent_hub.billing import charges
from agent_hub.consumption import prices
from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.outbox.base import PushContext
from agent_hub.outbox.bodies import RuntimeBody

SESSIONS = "SELECT org_id, wg_id, task_id, id FROM hub.session WHERE id = ANY(%s::uuid[])"


def runtime_bodies(parsed: Mapping[int, object]) -> dict[int, RuntimeBody]:
    """The `runtime` items among the checked bodies `parsed` (by `origin_seq`)."""
    return {seq: body for seq, body in parsed.items() if isinstance(body, RuntimeBody)}


def prepare_sent(push: PushContext, bodies: Mapping[int, RuntimeBody]) -> Callable[[], None]:
    """Send the reads for the push's `runtime` items `bodies` (`runtime_bodies`, at least one) the module docstring
    names; the returned call takes their answers into the push. The items may be more than the push then runs (another
    push of the device stored some meanwhile): what is read for them is used by nobody. An interval with an impossible
    date is left to its item."""
    device = push.device_row_sent()
    sessions = _sessions_sent(push, {body.bearer_id for body in bodies.values() if body.bearer_kind == "session"})
    times = [moment for body in bodies.values() for moment in _interval(body)]
    market = prices.market_sent(push.connection, min(times), max(times)) if times else None

    def read() -> None:
        device()
        sessions()
        if market is not None:
            push.market = market()
        quiet = {seq: body for seq, body in bodies.items() if _quiet(push, body)}
        push.quiet.update(quiet)
        charged = [body for body in quiet.values() if body.bearer_kind == "session"]
        if charged and push.platform_device() and sells_vms(push):
            push.charging = charges.read(push.connection, charged, push.now)

    return read


def _sessions_sent(push: PushContext, wanted: set[str]) -> Callable[[], None]:
    asked = push.connection.execute(SESSIONS, (sorted(wanted),)) if wanted else None

    def read() -> None:
        for org, wg, task, session in () if asked is None else asked.fetchall():
            push.sessions[str(session)] = (org, wg, task, session)

    return read


def _interval(body: RuntimeBody) -> tuple[datetime, ...]:
    try:
        return parse_time(body.from_), parse_time(body.to)
    except CryptoError:
        return ()


def _quiet(push: PushContext, body: RuntimeBody) -> bool:
    """The item's chain writes nothing itself and reads only what the push read already, besides the device's view
    (`PushContext.view`, which holds no value of an item, so its failure is the hub's and fails the push): a VM that is
    no dedicated Mac (its bookings), of a known session or of no session. Its charge, on a device whose VMs are charged,
    is left for the end of the push like its consumption (`agent_hub.billing.charges`). A new handler of `runtime` items
    has to be judged here (`test_runtime_batch.py` names the chain)."""
    if body.vm_kind == "mac":
        return False
    return body.bearer_kind != "session" or body.bearer_id in push.sessions


def session_ids(push: PushContext, session_id: str) -> tuple[UUID, UUID, UUID, UUID] | None:
    """`(org_id, wg_id, task_id, session_id)` of a session, None for an unknown one; read once per push."""
    if session_id not in push.sessions:
        _sessions_sent(push, {session_id})()
    return push.sessions.get(session_id)


def device_class(push: PushContext) -> str | None:
    """The stored class of the pushing device (`agent_hub.vm_size.class_sql`), None for a device without a class. Such a
    device gets no new VM, but a VM it still runs is computed all the same and recorded with an unknown class (NULL) -
    never with a fallback class and never with the class its runner reports (E-76: a device decides nothing)."""
    row = push.device_row()
    return None if row is None else row.vm_class


def sells_vms(push: PushContext) -> bool:
    """The Lima VMs of a platform device are charged: its stored class is a class sold, or it has none (as before the
    classes; owner decision of 2026-12-14: a device of a class that is not sold, M5, is never charged)."""
    stored = device_class(push)
    return stored is None or vm_size.sold(stored)
