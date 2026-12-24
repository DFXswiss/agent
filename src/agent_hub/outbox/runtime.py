"""What the `runtime` items of one push share (rule E-87, ADR-1191): read once per push, before the event phase locks
the scope heads.

A runner's meter sends one `runtime` item per holder of every running VM in one push every 5 s
(`agent_runner.billing.meter`). Each item used to read its session, the device's class and the price of each resource,
and to write each counter row and hour row, in statements of its own under the scope head of the workgroup: 15 per
item. Now `prepare` reads the sessions, the device's row and the market prices for all of them, and what they consumed
is written together at the end of the push (`ItemContext.together`, `agent_hub.consumption.outbox.write`).

- A session's organization, workgroup and task never change, so an ID read before the locks stays right; a session
  `prepare` did not find is looked up again by its item. Whether the device serves the organization is still judged
  when the item runs (`agent_hub.billing.outbox.served_session`), after the event phase.
- The market prices are append-only and never start in the past, so an entry added meanwhile starts after every
  interval that has ended.
- `PushContext.quiet` names the items whose chain runs no statement of its own (`_quiet`): they need no savepoint.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from uuid import UUID

from agent_hub import vm_size
from agent_hub.consumption import prices
from agent_hub.crypto.encoding import parse_time
from agent_hub.crypto.errors import CryptoError
from agent_hub.outbox.base import PushContext
from agent_hub.outbox.bodies import RuntimeBody

SESSIONS = "SELECT org_id, wg_id, task_id, id FROM hub.session WHERE id = ANY(%s::uuid[])"


def prepare(push: PushContext, parsed: Mapping[int, object]) -> None:
    """Read for the push's `runtime` items among the checked bodies `parsed` (by `origin_seq`) what the module docstring
    names; nothing for a push without one. An interval with an impossible date is left to its item."""
    bodies = {seq: body for seq, body in parsed.items() if isinstance(body, RuntimeBody)}
    if not bodies:
        return
    push.device_row()
    _read_sessions(push, {body.bearer_id for body in bodies.values() if body.bearer_kind == "session"})
    times = [moment for body in bodies.values() for moment in _interval(body)]
    if times:
        push.market = prices.market(push.connection, min(times), max(times))
    if push.together:
        push.quiet.update(seq for seq, body in bodies.items() if _quiet(push, body))


def _read_sessions(push: PushContext, wanted: set[str]) -> None:
    if wanted:
        for org, wg, task, session in push.connection.execute(SESSIONS, (sorted(wanted),)):
            push.sessions[str(session)] = (org, wg, task, session)


def _interval(body: RuntimeBody) -> tuple[datetime, ...]:
    try:
        return parse_time(body.from_), parse_time(body.to)
    except CryptoError:
        return ()


def _quiet(push: PushContext, body: RuntimeBody) -> bool:
    """The item's chain writes nothing itself and reads only what the push read already, besides the device's view
    (`PushContext.view`, which holds no value of an item, so its failure is the hub's and fails the push): a VM that is
    no dedicated Mac (its bookings), on a device whose VMs are not charged, of a known session or of no session. A new
    handler of `runtime` items has to be judged here (`test_runtime_batch.py` names the chain)."""
    if body.vm_kind == "mac" or (push.platform_device() and sells_vms(push)):
        return False
    return body.bearer_kind != "session" or body.bearer_id in push.sessions


def session_ids(push: PushContext, session_id: str) -> tuple[UUID, UUID, UUID, UUID] | None:
    """`(org_id, wg_id, task_id, session_id)` of a session, None for an unknown one; read once per push."""
    if session_id not in push.sessions:
        _read_sessions(push, {session_id})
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
