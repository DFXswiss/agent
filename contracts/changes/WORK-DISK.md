# WORK-DISK – the hub weighs the disk of a central work start

Spec: `docs/platform/spec/03-api.md` section 6.1, `docs/platform/spec/13-work-vm.md` sections 2 and 7, `contracts/changes/WORK-START.md`, ADR-1085 D3.
Amended by [ADR-5856](ADR-5856.md) (2027-01-02): no device keeps a VM in reserve, so the hub drops `workvm_disk_pool_mib`, the state `grant_yield` is removed and `workvm_disk_reclaim_mib` counts the stopped work VMs alone.

- Five optional counters of a device's `capacity` (`common.json#/$defs/capacity`), measured by the runner and judged only by the hub (rule E-76):
  - `workvm_disk_room_mib`: the disk a new work VM may still be promised now - the VM volume less the host reserve less the disks of every VM that is not deleted, at most what `WORKVM_DISK_QUOTA_GIB` leaves;
  - `workvm_disk_reclaim_mib`: the disk of the ready entries of the work VMs' warm pool and of the stopped work VMs, which a start drops when its disk is short;
  - `workvm_disk_pool_mib`: the room the ready agent pool VMs (state `pool`: no workgroup, no session) would add, at most what the quota leaves;
  - `workvm_disk_max_mib`: the most disk one work VM can ever get there - the VM volume less the host reserve, at most the quota;
  - `workvm_disk_base_mib`: the disk of the current work image's clone base; the hub's need of a size is at least that, since no clone gets less.
- A device of a class that is not held to the disk sum (M5) or with a volume of unknown size reports none of them; the hub then leaves the disk to the device's own check, as before.
- `POST /v1/device/work-start` (`api/device-work-start.response.json`) judges the disk of the size (`agent_hub.capacity.disk`): fits now, later, or never.
  - The caller's device gets no grant while the disk does not fit there now; the ticket waits with the reason `disk` and holds neither the device's one grant nor its turn.
  - A target of a move must hold the disk now; the caller's device is passed in the order while it does not.
  - Where only the ready agent pool's disk lets the start fit on the caller's device, the answer is the new state `grant_yield`, the hub's order to give that disk back.
    The runner claims only VMs in the state `pool` (never one a session took), each inside the device's admission lock together with the work VM's own row, so no pool refill takes the disk meanwhile; the claimed VMs are deleted after the lock, and the pool refills by itself once the disk is free again.
    Without the order the runner gives no agent pool VM away; the session never moves for its own device's warm reserve.
  - A new final state `impossible` with `reason`, `need_mib`, `max_mib` and `message`: `disk` when no device the session may use can ever hold the size (at once for a CI check, a subagent or a device without `capacity.move`), `wait` when the ticket waited for the disk or for the move of its task longer than the hub's backstop (`BACKSTOP`, 300 s, counted from when that wait began).
  - The ticket is closed with that answer; a further poll answers `closed`.
    The runner ends the start with `workvm_unavailable`: not retryable for `disk`, retryable after 61 s for `wait`.
  - After a device answered a release of the session `busy`, the start asks no new release for 60 s (`BUSY_HOLD`).
- `hub.work_start` gains `disk_mib`, `reason` and `yield_pool` (a renewal of a `grant_yield` answers `grant_yield` again) (migration `20261218034512_work_start_reason`).
- A device whose disk holds not even the smallest work VM now (or a clone of the base), counting what a start drops but not the warm agent pool, is strained for a new session (`STRAIN_DISK`, ADR-910): while another device is not strained, a new session goes there.
- `GET /v1/platform/fleet` gives every device `work_starts`: the live waiting tickets the device asked for, the age of the oldest and the count per reason; null when none waits.
  They are never part of `capacity.vms_queued`, which counts only the device's own queue.
  `agent-platform platform fleet` prints them as the hub sends them.
- **Deploy order: the hub first, then the runners.**
  A hub before this change refuses a heartbeat with the new counters; a runner before it reports none (the hub then judges as before) and ends a start the hub answers `impossible` with `workvm_unavailable`, retryable.
