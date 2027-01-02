"""Outbox handler extension of the switch area (ADR-027 section 4 `<area>/outbox.py:HANDLERS`, ADR-093 section 3): after
the base handler of `vm_state` stored the VM row (and refused a VM of another device), the switch status and the
successor of a switched VM are stored (`service.apply_report`). When the VM is deleted or replaced, the hub names the
next VM for its open sessions (`agent_hub.scheduler.vmnames.follow`, rule E-110) and wakes the device for it."""

from __future__ import annotations

from collections.abc import Mapping

from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK
from agent_hub.outbox.base import Handler, ItemContext
from agent_hub.outbox.bodies import VmStateBody
from agent_hub.scheduler import vmnames
from agent_hub.vmswitch.service import apply_report

DELETED = "deleted"
RECONCILE_HINT = "reconcile"


def vm_state(item: ItemContext, body: VmStateBody) -> None:
    apply_report(item.connection, body)
    if body.wg_id is None or (body.state != DELETED and body.replaced_by is None):
        return
    # the session rows after the global audit lock, the one order of `agent_hub.sessions.taskstate`
    item.connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
    if vmnames.follow(item.connection, body.vm_id, item.device, item.now):
        item.effects.hint(item.device, RECONCILE_HINT, {})


HANDLERS: Mapping[str, Handler] = {"vm_state": vm_state}
