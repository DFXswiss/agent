"""What the hub says about billing, from the last desired state (`GET /v1/device/state` section `billing`,
12-billing.md section 5, ADR-062).

- `api(desired)`: the hub accepts `runtime` items and the billing fields of `usage` items (`billing.api >= 1`). An older
  hub has no `billing` section; the runner then sends neither (the hub would refuse them).
- `active(desired)`: a price list is in force.
- `reservations(desired)`: the hub records the reserved capacity of every device's runtime items for the USD
  equivalent (`billing.api >= 2`, ADR-477 section 7): the meter runs on every device kind, also while no price list is
  in force, and its items name the VM's capacity.
- `bearers(desired)`: the hub takes `runtime` items of a bearer other than a session and with the device's class
  (`billing.api >= 3`, `BEARER_API`): a workgroup VM no session holds, a warm pool VM, a login VM, the device's class
  on every item.
- `bookings(desired)`: the hub takes the booking of a dedicated Mac on its `runtime` items (`billing.api >= 4`,
  `BOOKING_API`, ADR-1106).
- `ticks(desired)`: the hub takes the single measurements of a combined `runtime` item (`billing.api >= 5`, `TICKS_API`,
  ADR-062 section 3).
- `exhausted(desired, org_id)`: the organization's credit is used up (only while active; an org the hub does not list
  is not exhausted).
- `origin(conn, session)`: whose model access a session uses (AUD-04 W10): `platform` (the platform key; also a
  session whose access is not recorded yet, as for the cost basis), `operator` (bound to an operator subscription,
  ADR-052; `runner.operator_origin` keeps it after the binding is pruned) or `own` (the user's own subscription or API
  key).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from psycopg import AsyncConnection

from agent_runner.sessions.records import LocalSession


def section(desired: Mapping[str, Any] | None) -> Mapping[str, Any]:
    found = None if desired is None else desired.get("billing")
    return found if isinstance(found, Mapping) else {}


RESERVATIONS_API = 2
BEARER_API = 3
"""From this level - the hub of the VM packages, which takes a `runtime` item without a size name - the hub also takes
an item of a bearer other than a session (`bearer_kind` `workgroup`, `device`, `mac`) and the device's class
(`vm_class`, `contracts/outbox/objects.json` `body_runtime`); owner rule of 2026-12-14: every consumed capacity is
recorded."""
BOOKING_API = 4
"""From this level the hub takes the booking of a dedicated Mac on its `runtime` items (`booking_id`, ADR-1106,
contracts/changes/MAC-BOOKING-RUNTIME.md); an older hub refuses the field, so the runner names it to none."""
TICKS_API = 5
"""From this level the hub takes the `ticks` of a combined `runtime` item (ADR-062 section 3,
contracts/changes/ADR-062-ticks-of-a-runtime-item.md); an older hub refuses the field and could not charge a combined
item exactly, so the runner sends it an item per tick, as before."""


def level(desired: Mapping[str, Any] | None) -> int:
    """The hub's billing interface version; 0 without one."""
    value = section(desired).get("api")
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 1 else 0


def api(desired: Mapping[str, Any] | None) -> bool:
    return level(desired) >= 1


def reservations(desired: Mapping[str, Any] | None) -> bool:
    return level(desired) >= RESERVATIONS_API


def bearers(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `runtime` items without a session (`BEARER_API`)."""
    return level(desired) >= BEARER_API


def bookings(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `booking_id` on a `runtime` item of a dedicated Mac (`BOOKING_API`)."""
    return level(desired) >= BOOKING_API


def ticks(desired: Mapping[str, Any] | None) -> bool:
    """The hub takes `ticks` on a `runtime` item (`TICKS_API`)."""
    return level(desired) >= TICKS_API


def active(desired: Mapping[str, Any] | None) -> bool:
    return api(desired) and section(desired).get("active") is True


def exhausted(desired: Mapping[str, Any] | None, org_id: str) -> bool:
    if not active(desired):
        return False
    orgs = section(desired).get("orgs")
    entry = orgs.get(org_id) if isinstance(orgs, Mapping) else None
    return isinstance(entry, Mapping) and entry.get("exhausted") is True


async def origin(conn: AsyncConnection[Any], session: LocalSession) -> str:
    """The access origin of the session (module docstring)."""
    access = session.model_access or "platform"
    if access == "platform":
        return "platform"
    if access == "subscription":
        cursor = await conn.execute(
            "SELECT 1 FROM runner.operator_binding WHERE session_id = %s"
            " UNION ALL SELECT 1 FROM runner.operator_origin WHERE session_id = %s",
            (session.id, session.id),
        )
        if await cursor.fetchone() is not None:
            return "operator"
    return "own"
