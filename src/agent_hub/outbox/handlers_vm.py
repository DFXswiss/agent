"""Outbox item `vm_state` (03-api.md section 6.1, 02-data-model.md section 2.4): the `vm` row as the runner reports it.

A VM belongs to the device that reported it first; a report for a VM of another device is `403 forbidden`. A VM with
a workgroup needs `device:wg` (the device is assigned to that workgroup in its verified view), a pool VM
(`wg_id: null`) only the device itself. `created_at` is the hub time of the first report, `taken_at` the hub time the
VM got its workgroup (its first report with one, or a session taking a pool VM) or left `stopped` again (#1855),
`state_at` the device time
of the newest report, `stopped_at` the device time of the report that brought the VM to `stopped`, kept while it stays
stopped (a report of other holds moves `state_at` alone) and NULL in every other state; the row is kept for `deleted`
VMs (the scheduler and the monitoring ignore them).

`session.vm_id`: a device with the feature `vm.choice` (ADR-075) names the VM in its `session_transition` items.
A device without it runs one VM per workgroup (05-runner.md section 3) and names none, so a VM reported as
`assigning`/`running` for a workgroup becomes the VM of the open sessions (`ended_at` NULL) of that device and
workgroup; `link_session_vm` covers the opposite order. Those session rows are written after the global audit lock
(`agent_hub.sessions.taskstate`, module docstring): the item shares its transaction with no event of the push, which
so holds no scope head (`agent_hub.outbox.process`, rule 2), and the VM row comes before the audit lock as in
every writer of a VM row that audits (`agent_hub.vmswitch.service`).

Outbox item `goldens` (contracts/changes/VM-STAND.md): the golden images on the device, the whole set each time, stored
on the device's own row; the newest report wins (`handle_goldens`).
"""

from __future__ import annotations

from typing import Any

from agent_hub import signals
from agent_hub.audit.chain import AUDIT_LOCK, WAIT_AUDIT_LOCK
from agent_hub.device.features import VM_CHOICE, outdated_devices
from agent_hub.errors import HubError
from agent_hub.outbox.base import ItemContext, moment
from agent_hub.outbox.bodies import GoldensBody, VmStateBody
from agent_hub.vmswitch import goldens

ACTIVE_STATES = ("assigning", "running")
CHANGED = "device.vms"
"""The internal signal after the commit of a VM's report or of another set of goldens: an open platform overview shows
it at once (`agent_hub.platform.signals`, rule E-105)."""


def _tell(item: ItemContext) -> None:
    def emit() -> None:
        signals.emit(CHANGED, device_id=item.device)

    item.after.append(emit)


def chooses_vms(connection: Any, device: object) -> bool:
    """The device announced the feature `vm.choice` (it names the VM of each session itself)."""
    return not outdated_devices(connection, [str(device)], VM_CHOICE)


def handle(item: ItemContext, body: VmStateBody) -> None:
    """Insert or update the VM row of the device."""
    if body.wg_id is not None and not item.view().reads_wg(body.wg_id):
        raise HubError("forbidden")
    at = moment(body.at)
    # `taken_at`: the hub time the VM got its workgroup - at its first report with one, or when a pool VM (`wg_id`
    # NULL) is taken by a session - or left `stopped` again (its restart grows a disk the measured figures left out);
    # the disk reservations count it from then (#1855, `diskroom.RESERVED_SQL`)
    row = item.connection.execute(
        "INSERT INTO hub.vm (id, device_id, wg_id, state, golden_version, cpus, memory_mib, disk_gib, created_at,"
        " state_at, taken_at, stopped_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)"
        " ON CONFLICT (id) DO UPDATE SET"
        " wg_id = EXCLUDED.wg_id, state = EXCLUDED.state, golden_version = EXCLUDED.golden_version,"
        " cpus = EXCLUDED.cpus, memory_mib = EXCLUDED.memory_mib, disk_gib = EXCLUDED.disk_gib,"
        # a report of a VM that was stopped already keeps what is known, also when that is nothing
        " stopped_at = CASE WHEN hub.vm.state = 'stopped' AND EXCLUDED.state = 'stopped' THEN hub.vm.stopped_at"
        " ELSE EXCLUDED.stopped_at END,"
        " state_at = EXCLUDED.state_at, taken_at = CASE WHEN EXCLUDED.wg_id IS NOT NULL"
        " AND (hub.vm.wg_id IS DISTINCT FROM EXCLUDED.wg_id OR (hub.vm.state = 'stopped'"
        " AND EXCLUDED.state IN ('assigning', 'running'))) THEN EXCLUDED.taken_at ELSE hub.vm.taken_at END"
        " WHERE hub.vm.device_id = EXCLUDED.device_id RETURNING id",
        (
            body.vm_id,
            item.device,
            body.wg_id,
            body.state,
            body.golden_version,
            body.cpus,
            body.memory_mib,
            body.disk_gib,
            item.now,
            at,
            None if body.wg_id is None else item.now,
            at if body.state == "stopped" else None,
        ),
    ).fetchone()
    if row is None:
        raise HubError("forbidden")
    _tell(item)
    if body.wg_id is not None and body.state in ACTIVE_STATES and not chooses_vms(item.connection, item.device):
        # the session rows after the global audit lock, the one order of `agent_hub.sessions.taskstate`: a session's
        # transition holds the audit lock and waits for its row. The push holds no scope head here
        # (`agent_hub.outbox.process`, rule 2), and the VM row above comes before the audit lock, as in
        # `agent_hub.vmswitch.service.request_switch`, which holds the VM row and then audits.
        item.connection.execute(WAIT_AUDIT_LOCK, (AUDIT_LOCK,))
        item.connection.execute(
            "UPDATE hub.session SET vm_id = %s WHERE device_id = %s AND wg_id = %s AND ended_at IS NULL"
            " AND vm_id IS DISTINCT FROM %s",
            (body.vm_id, item.device, body.wg_id, body.vm_id),
        )


def handle_goldens(item: ItemContext, body: GoldensBody) -> None:
    """Store the golden images the device reports on its own row (`agent_hub.vmswitch.goldens`)."""
    if goldens.store(item.connection, item.device, body, moment(body.at)):
        _tell(item)


def link_session_vm(item: ItemContext, session_id: object) -> None:
    """Give an open session without a VM the active VM of its device and workgroup (module docstring)."""
    item.connection.execute(
        "UPDATE hub.session s SET vm_id = (SELECT v.id FROM hub.vm v WHERE v.device_id = s.device_id"
        " AND v.wg_id = s.wg_id AND v.state = ANY(%s) ORDER BY v.state_at DESC LIMIT 1)"
        " WHERE s.id = %s AND s.vm_id IS NULL AND s.ended_at IS NULL",
        (list(ACTIVE_STATES), session_id),
    )
