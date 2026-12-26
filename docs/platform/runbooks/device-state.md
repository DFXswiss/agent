# Runbook: prove that a VM left nothing on a runner device

Scope: the measured proof of rule [E-96](../KONZEPT.md#e-96) (amendment of 2026-12-26): a runner device looks the same after every VM.
`scripts/device_state.py` records the state of a device before a VM and after it ended and compares both; any difference fails.
Every step below only reads the device, and nothing is installed or left on it.

## 1. Before

1. Take a device that gets no other work during the measurement, else the difference belongs to the other VMs as well.
2. Read at the hub what it reserves on the device (`<device>` is its ID):

   ```sql
   SELECT coalesce((capacity->>'disk_container_growth_mib')::bigint, 0) FROM hub.device WHERE id = '<device>';
   ```

3. Record the device; the script goes through standard input:

   ```sh
   ssh <device> 'sudo /usr/bin/python3 - record --hub-reserved-mib <figure>' < scripts/device_state.py > before.json
   ```

## 2. The VM

Start one VM on the device, let it work, and end it.
Wait two heartbeats (30 seconds), so the hub has the device's new figures.

## 3. After

Repeat steps 2 and 3 of section 1 into `after.json` and compare:

```sh
python3 scripts/device_state.py compare before.json after.json
```

The exit code is 0 without a difference, 1 with one and 2 when a record is unusable.
Each line names the volume, entry, process, account, mount or reservation that differs, with both values.

macOS writes to its own volumes at any time.
Take two records without a VM between them first; the largest change of a volume in them is the drift, which `--drift-mib <n>` allows for the volumes alone.
Report the drift together with the result.

## 4. What still differs today

- The runner's PostgreSQL and its logs lie below the runner's home and grow while it runs; they are open deviations that ML-11 and ML-12 of [runner-host-inventory.md](../runner-host-inventory.md) remove.
- A stopped VM is a VM that has not ended (ADR-2020, O-2020-5): delete it before the second record.
