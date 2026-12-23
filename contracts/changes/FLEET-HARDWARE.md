# FLEET-HARDWARE – the real RAM and disk of every device in the platform overview

Additive changes (ADR-027 section 3).
03-api.md section 4.11, 08-monitoring.md section 1.2, 06-web.md section 7.6.

- `api/platform-fleet.response.json`: the optional `disk_free_bytes` of every device, the free space of the volume its VMs write to, `disk_limit_bytes` less `disk_used_bytes` of its newest sample.
  It is null exactly when that sample's `disk_share` is null: no sample, a missing value, no positive limit or a used value above the limit.
- `api/platform-fleet.response.json`: the optional `disk_total_bytes`, `disk_free_bytes` and `disk_devices` of `hardware_total`, the sums of the volume size and of the free space over the listed devices that are online, whose newest sample is not stale and whose `disk_free_bytes` is not null, with their number.
  An offline device or an old sample is left out of the sums, so the count below the total shows it; such a device keeps its own `disk_free_bytes`.
  A sum is null while no listed device has one.
- `api/config.response.json`: the switch `fleet_device_hardware` of `features`.
  While it is on, the web shows in the device table of `/platform/fleet` the physical RAM of a device with the RAM in use measured on it (`mem_used_bytes` and `mem_limit_bytes` of its newest sample) instead of the VM memory budget, a disk column with the used share and the free space, and the disk sums in the total row.
  The RAM and the disk of a device that is offline or whose sample is old are greyed with "(last report)", as the CPU of the table is whatever the switch.
  Off, the page shows the table as before, except that an old CPU value is greyed as well.

The hub serves the new fields whatever the switch, computed from the rows its read of the overview already has: no new statement.
An older hub sends none of them, and the web then shows a dash where it would show them.

The runner measures the used disk of a device as the volume's total less its available space (`agent_runner.metrics.parsers.parse_df` then, `agent_runner.metrics.device.volume` since #1865), never df's column `Used`, which on APFS counts the one volume and not the other volumes of the shared container.
This changes no contract: `disk_used_bytes` keeps its name and type, and the free space of a device is now what really limits it.
Stored samples and their rollups keep df's column `Used`, so the disk chart of a device steps up at the update of its runner.
A device whose runner is not yet updated reports samples of the old formula, whose `disk_free_bytes` overstates the free space until its runner is updated; with the df answer of `tests/platform/runner/metrics/fixtures/df.txt` about 126.8 GiB instead of about 102.3 GiB.
There is no runner version raise: the next runner release updates every device, and a raised minimum would stop the hub's work placement on a device below it (KONZEPT E-89).
