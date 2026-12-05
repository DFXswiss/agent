"""Outbox item `session_transition` (03-api.md section 6.1): session row, transition, task derivation and frames.

The step itself is `agent_hub.sessions.transitions.apply` (HUB-09) with the device as reporter: it checks
`device:session` (`404 not_found` for an unknown session, `403 forbidden` for a session of another device), the reason
of the state and the state machine (`400 request_invalid` for a refused step, which the push acknowledges as
`rejected`, the result names the hub's state of the session, HOT-44); the current state again changes nothing. A
transition with `resync` (HOT-44) is the runner's full current state after such a refusal: the hub takes it from
every state that has not begun to end (`agent_hub.sessions.derive.resync_step`). `at` is the device clock, the
receive time is the push's. A transition that names its VM (`vm_id`, ADR-075: a workgroup may have several VMs on
a device) sets `session.vm_id` unless that VM is known as another device's or another workgroup's; otherwise, on a
device without the feature `vm.choice` (one VM per workgroup), an open session without a VM takes the active VM of
its device and workgroup (`handlers_vm.link_session_vm`). `wait_until` and `dfx_choice` (KOR-50) are stored with a
`suspended` transition of reason `model_quota_exhausted` only.

ADR-631: the `stopping` and `stopped` with `device_short` of a cut session name the cut turn's prompt
(`prompt_event_id`, recorded by `apply`). Before an `idle` is applied, while the gate of the push is on, the room of a
task with `move_after_turn` is computed without a lock (`agent_hub.capacity.rebalance.prepare_after_turn`), so the
transition only re-reads the bookings under its locks.
"""

from __future__ import annotations

from agent_hub.capacity import rebalance
from agent_hub.outbox.base import ItemContext, moment
from agent_hub.outbox.bodies import SessionTransitionBody
from agent_hub.outbox.handlers_vm import chooses_vms, link_session_vm
from agent_hub.sessions.transitions import apply


def handle(item: ItemContext, body: SessionTransitionBody) -> None:
    """Apply the reported transition and keep its frames and signals for after the commit."""
    prepared = (
        rebalance.prepare_after_turn(
            item.connection,
            body.session_id,
            item.now,
            gate=item.push.capacity_move,
            online=item.push.online_seconds,
        )
        if body.state == "idle"
        else None
    )
    applied = apply(
        item.connection,
        body.session_id,
        body.state,
        body.reason,
        moment(body.at),
        received_at=item.now,
        reported_by=item.device,
        agent_version=body.agent_version,
        model_access=body.model_access,
        model_id=body.model_id,
        wait=(None if body.wait_until is None else moment(body.wait_until), bool(body.dfx_choice)),
        resync=bool(body.resync),
        restored_object=body.restored_object,
        cut_prompt=body.prompt_event_id,
        after_turn=prepared,
    )
    if body.vm_id is not None:
        item.connection.execute(
            "UPDATE hub.session s SET vm_id = %s WHERE s.id = %s AND s.device_id = %s AND NOT EXISTS (SELECT 1"
            " FROM hub.vm v WHERE v.id = %s AND (v.device_id <> s.device_id OR v.wg_id IS DISTINCT FROM s.wg_id))",
            (body.vm_id, body.session_id, item.device, body.vm_id),
        )
    elif not chooses_vms(item.connection, item.device):
        link_session_vm(item, body.session_id)
    item.effects.extend(applied.effects)
