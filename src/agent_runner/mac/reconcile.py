"""Reconcile step `mac` (order 46, after the work VMs; ADR-325 section 5, ADR-1106 section 3): on every desired state of
the hub the Macs of the tasks it names closed are released (`task_closed`) and those of organizations whose credit is
used up on a platform device (`credit_exhausted`; a booked Mac only after its minimum period, which is paid). The hub is
untrusted: it can only make the device give up a Mac early, keep a booked Mac until its booking's end, and give a booked
Mac only to an active session of the booking's workgroup on this device.

While the desired state carries `mac_bookings` (the hub decides bookings, ADR-1106):

- every entry is carried out (`Macs.follow`): a member's booking that has no box here yet gets a free one for its
  holder, and a holder a member assigned gets the Mac (its `holder_seq` above the one carried out);
- a booked Mac ends at its booking's `ends_at` there - earlier than its own `until` when a member ended the booking,
  later when the hub moved the end with the booking's start (ADR-1106 section 2: the duration counts from the start) -,
  never before the end of its minimum period; a booked Mac whose booking the section no longer lists ends once its
  minimum period passed. The hub can so keep a booked Mac only as long as its booking lasts, which an order of a
  `mac.request` can already do;
- an entry marked `cancelled` (a member cancelled the booking while it waited for its box, ADR-1106 section 2: it costs
  nothing) books no box, and the Mac this device booked for it before the cancel reached it ends at once (`expired`),
  without waiting for its minimum period: the booking never started, so no minimum period is paid, and the hub charges
  the Mac's runtime nothing. That only makes the device give up a Mac early, which the hub can already do.

Entries that are not well formed are ignored."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from agent_runner.mac import records
from agent_runner.mac.service import existing
from agent_runner.reconcile.engine import Run
from agent_runner.registry import ReconcileStep
from agent_runner.workvm.reconcile import closed_tasks

FIELD = "mac_bookings"
ENTRY = {"booking_id": str, "wg_id": str, "ends_at": str, "minimum_hours": int}
"""The fields an entry needs to be carried out (`holder_session_id` and `holder_seq` may be null)."""


def entries(desired: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The well-formed entries of the section `mac_bookings` (none without the section)."""
    section = desired.get(FIELD)
    found: list[Mapping[str, Any]] = []
    for item in section if isinstance(section, list) else []:
        if isinstance(item, Mapping) and all(isinstance(item.get(name), kind) for name, kind in ENTRY.items()):
            try:
                datetime.fromisoformat(str(item["ends_at"]).replace("Z", "+00:00"))
            except ValueError:
                continue
            found.append(item)
    return found


def cancelled(entry: Mapping[str, Any]) -> bool:
    """The entry names a booking a member cancelled before it started (module docstring)."""
    return entry.get("cancelled") is True


def booking_ends(desired: Mapping[str, Any]) -> dict[str, datetime] | None:
    """`booking_id` -> `ends_at` of the live bookings of the section `mac_bookings` (a cancelled one is no live
    booking); None when the desired state has no such section."""
    if not isinstance(desired.get(FIELD), list):
        return None
    return {
        str(item["booking_id"]): datetime.fromisoformat(str(item["ends_at"]).replace("Z", "+00:00"))
        for item in entries(desired)
        if not cancelled(item)
    }


async def step(run: Run) -> None:
    macs = existing(run.context)
    if run.desired is None or macs is None:
        return
    for task_id in closed_tasks(run.desired):
        await macs.close_task(task_id)
    now = macs.deps.now()
    for mac in await records.live(macs.deps.db, "assigned"):
        paid = mac.minimum_until is not None and now < mac.minimum_until
        if macs.deps.exhausted(mac.org_id) and not paid:
            await macs.end(mac, reason="credit_exhausted")
    ends = booking_ends(run.desired)
    if ends is None:
        return
    for entry in entries(run.desired):
        if cancelled(entry):
            await macs.cancel(str(entry["booking_id"]), str(entry["wg_id"]))
        else:
            await macs.follow(entry)
    for mac in await records.live(macs.deps.db, "assigned"):
        if mac.booking_id is None or mac.minimum_until is None:
            continue
        end = ends.get(mac.booking_id)
        until = max(mac.minimum_until, min(mac.until, now) if end is None else end)
        if until != mac.until:
            await records.set_mac(macs.deps.db, mac.id, expect=("assigned",), until=until)


STEPS = [ReconcileStep(46, "mac", step)]
