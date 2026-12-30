"""Whether the hub's CI controller leads (`hub.ci_controller`, migration `20261230133000_hub_ci_controller`).

A device's CI controller asks the hub for its starts every few seconds (`GET /v1/device/ci-starts`). While one does, it
reports the checks of the heads and the hub takes none. `SILENT` after the last question the hub leads, by itself, also
when the device died. Only time in which a question could reach the hub counts: a hub that did not look for `AWAY` was
down itself and waits from the start (`look`). Once it leads it goes on leading, also after a restart, until a device's
controller asks again. Then it takes no further head and brings those it took to their end (`jobs`), so no check run
stays unfinished; those the device left it ends once it leads (`checkruns.close`).

Every device may ask that question for its own workgroups. It counts only from a device that can run the controller of
these checks: a platform device with a workgroup in an organization whose repository the platform checks
(`light.PLATFORM`). An organization's own device never silences the hub."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from agent_hub.coordinator import light
from agent_hub.db.pool import transaction

SILENT = timedelta(minutes=5)
"""How long no device's controller has asked before the hub leads."""
AWAY = timedelta(seconds=60)
"""A hub that did not look for this long was down, and the silence it did not hear counts for nothing."""
NOTED_EVERY = timedelta(seconds=60)
"""The time of a question is written at most this often."""
LOOKED_EVERY = timedelta(seconds=15)
"""The time of a look is written at most this often."""
HEARD = (
    "UPDATE hub.ci_controller SET heard_at = %s, leads = false WHERE id = 1 AND heard_at <= %s"
    " AND EXISTS (SELECT 1 FROM hub.device d WHERE d.id = %s AND d.kind = 'platform')"
    " AND EXISTS (SELECT 1 FROM hub.core_repo r WHERE r.org_id = ANY(%s::uuid[]) AND r.full_name = ANY(%s::text[])"
    " AND r.unlisted_at IS NULL AND r.coordinated)"
)
AGAIN = "UPDATE hub.ci_controller SET heard_at = %s, seen_at = %s WHERE id = 1 AND NOT leads AND seen_at <= %s"
LEAD = "UPDATE hub.ci_controller SET leads = true WHERE id = 1 AND NOT leads AND heard_at <= %s"
LOOKED = "UPDATE hub.ci_controller SET seen_at = %s WHERE id = 1 AND NOT leads AND seen_at <= %s"


def heard(pool: Any, device: UUID, orgs: Iterable[str], now: datetime) -> None:
    """`device` asked for the starts of its workgroups, which are in `orgs`; nothing unless it can run the controller
    (module docstring)."""
    with transaction(pool) as connection:
        connection.execute(HEARD, (now, now - NOTED_EVERY, device, list(orgs), list(light.PLATFORM)))


def leads(connection: Any) -> bool:
    row = connection.execute("SELECT leads FROM hub.ci_controller WHERE id = 1").fetchone()
    return row is not None and bool(row[0])


def holds(connection: Any) -> bool:
    """Whether the hub still leads, held until the transaction ends: a device's question (`heard`) waits for it, so what
    the hub takes in this transaction was the hub's to take."""
    row = connection.execute("SELECT leads FROM hub.ci_controller WHERE id = 1 FOR SHARE").fetchone()
    return row is not None and bool(row[0])


def look(connection: Any, now: datetime) -> bool:
    """The hub looks whether it leads now, and takes the lead after the silence (module docstring)."""
    if leads(connection):
        return True
    if connection.execute(AGAIN, (now, now, now - AWAY)).rowcount:
        return False
    if connection.execute(LEAD, (now - SILENT,)).rowcount:
        return True
    connection.execute(LOOKED, (now, now - LOOKED_EVERY))
    return False
