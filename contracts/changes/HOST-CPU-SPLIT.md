# HOST-CPU-SPLIT – the CPU of a device over the whole interval, and what used it

Additive changes (ADR-027 section 3) and one changed meaning.
08-monitoring.md sections 1 and 1.2, 02-data-model.md section 2.8, 03-api.md section 4.11.
Storage: hub migration `20270102160500_host_cpu_split.sql` (the columns `cpu_vm_ratio` and `cpu_platform_ratio` of `hub.metric_sample`).

## The sample of a device

- `cpu_ratio` keeps its name, type and unit (1.0 = one core).
  It is now the mean between two sampling rounds, from the CPU tick counters of the host, instead of the second sample of `top -l 2 -s 1`, which covered one second within the runner's own sampling round.
- `cpu_ratio` is null in the first round of a runner, after a counter went back and while no tick passed; it is never 0 for a value that was not measured.
- `outbox/objects.json#/$defs/metric_sample`: the optional `cpu_vm_ratio` and `cpu_platform_ratio`, for `entity_kind` `device` only (the hub refuses a value on any other sample).
  `cpu_vm_ratio` is the CPU of the processes that run the VMs of the host, of every account.
  `cpu_platform_ratio` is the CPU of the runner's own processes: its service with every process it waited for, the host agents and connections of its VMs, and its store.
  Both are cores over the same interval as `cpu_ratio`, and null in the first round, where a source gave nothing, above what all cores can give in the interval and on a host that is no Mac.
- `api/device-state.response.json`: `report_host_cpu`, always true from this hub; absent from an older hub.

## The platform overview

- `api/platform-fleet.response.json`: the optional `cpu_split` of every device, `{vms, platform, rest}` in cores with 4 decimals, or null.
  `rest` is `cpu_ratio` less the two parts, never below 0: the parts come from counters read one after the other, so they may add up to a little more than the whole.
  It is null unless `cpu_ratio` and both parts were measured.
- `hardware_total` gains the optional `cpu_vms_cores`, `cpu_platform_cores`, `cpu_rest_cores` and `cpu_split_devices`: the sums of the three parts over the listed devices that are online, whose newest sample is not stale and whose `cpu_split` is not null, with their number.
  A sum is null while no listed device has one.
- The two parts are no fields of `latest`, which a VM shares: a device names them as `cpu_split` alone.
- The stored answer has the form 7 (`fleet_store.FORM`): a hub of the form 6 cannot subtract a retired device from the new sums.
  Until the start build of a release ends, a reader gets `503 unavailable` with `Retry-After: 1`.

## A stale sample gives no figure

While `stale` is true, these fields of a device are null; before, they kept the figure of the old sample:

- `cpu_share`;
- `disk_free_bytes` (this replaces the sentence of FLEET-HARDWARE that such a device keeps its own);
- `free_shares.cpu`, `free_shares.memory` and `free_shares.disk`, without the stand-in of the load measurement;
- `cpu_split`, which is new.

`latest` keeps the old sample with its time `ts`, so a client may still show the last report as such.
`load`, `load_use` and `memory_use` come from the heartbeat, not from the sample, and stay as they are.
The orders `cpu`, `memory` and `disk_use` of `part=devices` place a stale device with those without a value.
The sums of `hardware_total` and the figures of `summary` left out a stale sample before and still do.

## The step in the series

Stored samples and their rollups keep their values, and nothing computes them again.
The CPU chart of a device therefore changes its meaning at the update of its runner: before it, each point is one second of the sampling round, which the round itself raised; after it, the mean of the whole interval, as a rule lower.
The split has no history before that update, and is kept with the raw samples only.

## Versions side by side

- A runner names the two parts only while its device state carries `report_host_cpu`, so hub and runner may be released in either order.
- Older runner: it sends neither part, and `cpu_split` is null.
- Hub rolled back: the runner stops naming them with the next device state.
  An item it queued before that is refused by the older hub (`request_invalid`), and its samples are missing.
- There is no runner version raise of the minimum (KONZEPT E-89).
