"""Reconcile step `mac` (order 46, after the work VMs; ADR-325 section 5, ADR-1106 section 3): on every desired state of
the hub the Macs of the tasks it names closed are released (`task_closed`) and those of organizations whose credit is
used up on a platform device (`credit_exhausted`; a booked Mac only after its minimum period, which is paid). The hub is
untrusted: it can only make the device give up a Mac early.

While the desired state carries `mac_bookings` (the hub decides bookings, ADR-1106), a booked Mac ends at its
booking's `ends_at` there - also earlier than its own `until`, when a member ended the booking -, never before the end
of its minimum period; a booked Mac whose booking the section no longer lists ends once its minimum period passed.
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


def booking_ends(desired: Mapping[str, Any]) -> dict[str, datetime] | None:
    """`booking_id` -> `ends_at` of the section `mac_bookings`; None when the desired state has no such section."""
    section = desired.get(FIELD)
    if not isinstance(section, list):
        return None
    found: dict[str, datetime] = {}
    for item in section:
        if not isinstance(item, Mapping):
            continue
        booking, ends = item.get("booking_id"), item.get("ends_at")
        if not isinstance(booking, str) or not isinstance(ends, str):
            continue
        try:
            found[booking] = datetime.fromisoformat(ends.replace("Z", "+00:00"))
        except ValueError:
            continue
    return found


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
    for mac in await records.live(macs.deps.db, "assigned"):
        if mac.booking_id is None or mac.minimum_until is None:
            continue
        end = ends.get(mac.booking_id, now)
        until = max(mac.minimum_until, min(mac.until, end))
        if until < mac.until:
            await records.set_mac(macs.deps.db, mac.id, expect=("assigned",), until=until)


STEPS = [ReconcileStep(46, "mac", step)]
