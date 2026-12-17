# CAPACITY-STATE – the capacity warning says what is really short

ADR-027 section 3 (additive).
Follows DEVICE-CPU.
No vector changes: the signed enrollment bodies keep the five base
counters; only the heartbeat carries the new counters.
The guest validates no part of `$defs/capacity`
(`scripts/guest_version.py`), so its version stays.

Cause (owner, 2026-12-04): a Mac mini showed "Kapazität knapp: Arbeitsspeicher" with 12.4 GB of its RAM measurably
free and one free VM slot.
Its runner reported `memory_free_mib = 0` because that one figure was the room less the RAM
of the work VMs waiting in its queue (DEVICE-CPU, since DFXswiss/agent#523); the hub could not tell a queue from a host
that is short of memory, and `vm_slots_free = 1` (derived from the room before the queue) contradicted it.

- `common.json#/$defs/capacity`: `memory_free_mib` is again the room before the queue (the figure `vm_slots_free` is
  derived from: on a measured host the really free RAM less the VMs still settling, within the device's count of VMs;
  without a measurement the smaller of that and the room the promise leaves - ADR-364 addendum of 2026-12-15), and
  five optional counters name its inputs (`vm.lifecycle.VmManager.report`):
  - `memory_measured_free_mib`: the RAM above the reserve the host really has free (measured), whatever the promise;
  - `memory_promised_mib` and `memory_promise_max_mib`: the memory promised to the VMs and how much may be promised
    (the bounded overcommit of ADR-364, which bounds the room only of a host whose memory is not measured);
  - `memory_queued_mib` and `vms_queued`: the work and CI VMs waiting in the device's queue and their RAM.
- `common.json#/$defs/capacity_reasons`, and `capacity_reasons` next to `capacity_low` in every device list of the
  API (`org-devices`, `workgroup-get` (`objects.json` workgroup device), `workgroup-device-candidates`,
  `monitoring-overview`, `platform-fleet`): the hub's reasons (`agent_hub.scheduler.core.Capacity.reasons`), each figure
  short below a tenth of `vm_memory_budget_mib`: `cpu`; `memory` (really free RAM short); `promised` (the RAM is free,
  the promise leaves too little); `queued` (the VMs waiting in the queue leave too little once they have their RAM -
  beside `memory` or `promised` as well, alone when the RAM itself is free); `slots` (a runner that reports no free
  memory).
  `capacity_low` is true exactly when the list is not empty; it is the same warning as before,
  so the placement order does not change: the hub still ranks a device by its free RAM less its queue
  (`Capacity.host_free_mib`; ADR-471 and ADR-631 name that figure).
- Old data: a stored `device.capacity` of a runner before this change has `memory_free_mib` less its queue and none of
  the new counters; the hub reads it as before (`host_free_mib` subtracts no queue, a short figure is `memory`), and the
  next heartbeat of an updated runner replaces it.
  No sample or history stores these counters.
- Web: the device card names the reason in its badge (red for `cpu`, `memory`, `slots`; amber for `promised` and
  `queued`), colours both bars by the reasons, shows the promised and the queued memory under the measured memory bar,
  and its (i) gives each figure with the hub's verdict.
  The monitoring and fleet screens and the assign dialog name the
  same reasons.
  The agent tool's `device list` and `monitoring` carry `capacity_reasons`.
  The queue is every work and
  CI VM waiting in the device's queue, so the texts say "VMs", not "work VMs".
- Doubles: the web suite's device double (`scripts/hub_test_director.py`) reports the new counters as a current runner
  does, with a queue and a full promise on request (`web/e2e/devices/capacity.spec.ts`).
- Fixtures: `ws/device/heartbeat` valid `memory-queue`; `api/org-devices.response` valid `capacity-reasons`, invalid
  `capacity-reason-unknown`.

Roll-out: hub first, then runners.
An older hub closes a heartbeat with an unknown capacity counter (1008); an older
runner sends none of them and is judged as before; an older web client ignores `capacity_reasons`.

**Amended by [E-71.md](E-71.md) (ADR-819, 2026-12-08).**
The reason `cpu` leaves `capacity_reasons` (the list is
`memory`, `promised`, `queued`, `slots`), and the sentence above about the placement order ends: the hub no longer
ranks a device by its free RAM less its queue (`Capacity.host_free_mib` only feeds the reason `queued`), it places a
session on the eligible device with the lowest load score.
The memory counters and `capacity_low` with its memory
reasons stay: they say whether a new VM has room, and order nothing.

**Amended by ADR-1452 (2026-12-16, rule E-71 as changed; no contract change).**
The hub places a session on the eligible device with the smallest occupancy once it takes the work, then the lowest
load score, then the devices in turn.
The web's badge is red for `memory` and `slots`
and amber for `promised` and `queued`.
