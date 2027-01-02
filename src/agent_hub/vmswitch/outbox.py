"""Outbox handler extension of the switch area (ADR-027 section 4 `<area>/outbox.py:HANDLERS`, ADR-093 section 3): after
the base handler of `vm_state` stored the VM row (and refused a VM of another device), the switch status and the
successor of a switched VM are stored (`service.apply_report`). When the VM is deleted or replaced and the hub named it
for open sessions, the scheduler's thread names their next VM after the answer
(`agent_hub.scheduler.vmnames.follow_all`, rule E-113) and wakes the device for it: the push takes no lock for that and
only asks whether there is such a session."""

from __future__ import annotations

from collections.abc import Mapping

from agent_hub.outbox.base import Handler, ItemContext
from agent_hub.outbox.bodies import VmStateBody
from agent_hub.scheduler.core import VM_GONE_SIGNAL
from agent_hub.vmswitch.service import apply_report

DELETED = "deleted"
NAMED_SQL = "SELECT 1 FROM hub.session WHERE named_vm_id = %s AND ended_at IS NULL LIMIT 1"
"""Whether the hub named the VM for an open session, by the index `session_named_open`."""


def vm_state(item: ItemContext, body: VmStateBody) -> None:
    apply_report(item.connection, body)
    if body.state != DELETED and body.replaced_by is None:
        return
    if item.connection.execute(NAMED_SQL, (body.vm_id,)).fetchone() is not None:
        item.effects.signal(VM_GONE_SIGNAL, device_id=item.device)


HANDLERS: Mapping[str, Handler] = {"vm_state": vm_state}
