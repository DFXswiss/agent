# DISK-MEASURED – contract changes

Amended by [DISK-FREE](DISK-FREE.md) (ADR-2928): the free space with a reserve decides, no longer the growth, and what a
start would take back or the pool would give back is no room.
Amended by [ADR-5856](ADR-5856.md) (2027-01-02): no device keeps a VM in reserve, so every new VM is a clone and the hub
drops `pool_ready`, `vm_pool_cpus` and `workvm_disk_pool_mib`.

Owner order of 2026-12-19 (#1855): the runners report every usable disk to the hub, measured; the hub alone allocates.
The aggregate disk quota of the work VMs (`WORKVM_DISK_QUOTA_GIB`, the APFS quota of the work volume) and every disk
model of the device's own (`workvm_disk_room_mib` with its host reserve of 40 GiB) are retired; the runner keeps only
the last physical check of a clone.

## Capacity of a heartbeat (additive)

`common.json#/$defs/capacity` gets optional counters, each in MiB:

- `disk_container_free_mib`: the free space of the APFS container of the VM storage, measured and rounded down.
  What the host holds - macOS, images, stores, the written blocks of every VM - is already out of it.
- `disk_container_growth_mib`: what every VM disk that is not deleted may still take, summed and rounded up: its nominal
  size less only the blocks known to be its own - its allocated blocks less those of the base it was cloned from, which
  bound what it shares -; blocks APFS may share count as not its own, so a written block counts once.
- `disk_work_free_mib` and `disk_work_growth_mib`: the same for a legacy work volume while it has a limit of its own (a
  former APFS quota); absent once the volume has none.
- `vm_pool_cpus`: the cores of the device's ready agent pool VMs (`pool_ready`).
- `disk_measured_s`: when the device measured these figures, its wall clock in whole seconds since 1970, taken before
  the measurement.
- `workvm_disk_reclaim_mib` (an existing counter, again with these figures): what a work start takes back by itself
  when its disk is short - the ready work VM pool entries and the stopped work VMs, each with its nominal disk.

A volume's free space comes with its growth or not at all; incomplete figures are never read with a growth of 0.

## The hub's decision

The hub computes the room per volume: its free space less the growth of its disks less what the hub promised on the
device that the measurement does not hold (`agent_hub.scheduler.diskroom.reservations`): the work starts granted
(`hub.work_start.granted_at`), the live attempts of placed test runs on the device as their target
(`hub.run_placement.created_at`, ADR-1776) and the session VMs created or taken from the pool (`hub.vm.disk_gib`, `taken_at`) after
`disk_measured_s` less a margin of
60 seconds (clocks, the time from a grant to the runner's row) - for a runner without it, after the hub received its
capacity -, and for every workgroup with sessions placed on the device whose VM is not known yet the disk of the new
session VMs they need by the placement's own count (one for a runner that measures each VM's room), also beside a live
VM of the workgroup: the runner clones a new VM when that one is full, which the hub cannot see.
A placed test run has live attempts only while the hub's switch `placed_test_runs` is on (`src/agent_hub/features.json`); while it is off the job `runplace.switched_off` ends every live attempt.
A placement reads them again after the placement lock (`scheduler.load.refreshed`), so nothing placed meanwhile is
promised twice.
The smaller room of the volumes a disk lands on binds: a work VM on a legacy work volume needs both, a session VM only
the container.
No headroom is subtracted on top (`HEADROOM_MIB` 0): what the host holds is already out of the measured free space.

- A work start (`capacity.starts`) gets its grant only where its disk fits now, with what it takes back by itself
  (`workvm_disk_reclaim_mib`); the clone base of the work image is the least a work VM needs (`workvm_disk_base_mib`).
  Its grant reserves that larger disk (`hub.work_start.disk_mib`), also after its ticket closed, until a measurement holds it.
- A session placement (`scheduler.core.Candidate.fit`) needs the disk of the new session VMs it adds - the pending
  sessions' and its own, 15 GiB per core of the workgroup's session VM on the device's class -, of which a ready agent
  pool VM of the same cores needs none; the work image's base never binds it, and its own workgroup's pending session
  VM is not reserved a second time.
  Beside a live, stopped or pending VM of the workgroup a session of a runner that measures each VM's room
  (`sessions_per_vm` 0) needs the disk of the one new VM it may cause too, since the runner clones one when that VM is
  full and the reservations hold it: the disk is promised once, whichever placement comes first.
  The ready pool VMs serve the new VMs of their cores of every workgroup once until the next heartbeat: the other
  workgroups' pending VMs are reserved as clones, and only the claims beyond the pool need disk, so one pool VM is never
  promised to two placements.
  A pool VM a session took holds its disk in the reservations from the take (`hub.vm.taken_at`), while the
  measurement's `pool_ready` may still offer it, and a work start granted with the pool's disk (`grant_yield`) leaves no
  room for a claim on it.
  A stopped session VM is out of the measured growth (its restart grows it again): while an occupying session names
  it - placed onto it or resumed - the hub reserves its disk, a placement that restarts it needs that disk unless it is
  reserved already, and once it leaves `stopped` it counts from then (`hub.vm.taken_at`) until a measurement holds it.
- A device's strain `disk` (`Capacity.strain`) comes from the measured room when the device reports it.

A runner before these figures is judged as before (`workvm_disk_room_mib`, `disk_free_mib` against the exact need).

## Roll-out

The hub first: an older hub refuses a heartbeat that carries these counters.
Hub migrations `20261219213156_work_start_granted_at` and `20261220024000_vm_taken_at` (nullable columns),
`20261219213157_work_start_granted_at_index`, `20261220024001_vm_device_counted_index` and
`20261220024002_vm_device_stopped_index` (three indexes built concurrently).
