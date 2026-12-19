# DISK-MEASURED – contract changes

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

A volume's free space comes with its growth or not at all; incomplete figures are never read with a growth of 0.

## The hub's decision

The hub computes the room per volume: its free space less the growth of its disks less what the hub granted on the
device since its capacity last changed (`agent_hub.scheduler.diskroom.reservations`: the work starts granted since then,
`hub.work_start.granted_at`, and the session VMs created since then with their disk, `hub.vm.disk_gib`).
The smaller room of the volumes a disk lands on binds: a work VM on a legacy work volume needs both, a session VM only
the container.
No headroom is subtracted on top (`HEADROOM_MIB` 0): what the host holds is already out of the measured free space.

- A work start (`capacity.starts`) gets its grant only where its disk fits now; the clone base of the work image is
  the least a work VM needs (`workvm_disk_base_mib`).
- A session placement (`scheduler.core.Candidate.fit`) needs the disk of the new session VMs it adds - the pending
  sessions' and its own, 15 GiB per core of the workgroup's session VM on the device's class -, of which a ready agent
  pool VM of the same cores needs none; the work image's base never binds it.
- A device's strain `disk` (`Capacity.strain`) comes from the measured room when the device reports it.

A runner before these figures is judged as before (`workvm_disk_room_mib`, `disk_free_mib` against the exact need).

## Roll-out

The hub first: an older hub refuses a heartbeat that carries these counters.
Hub migrations `20261219213156_work_start_granted_at` (a nullable column),
`20261219213157_work_start_granted_at_index` and `20261219230541_vm_device_created_index` (two indexes built
concurrently).
